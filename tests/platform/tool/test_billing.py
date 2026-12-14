"""`billing --org` and `task charges --task` against the hub double, with the web client's checks of the answers
(`web/src/core/billing/billing.ts`)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from agent_platform import billing as billing_module
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.billing import PRICES, billing, consumption
from .fakes.sessions import add_session
from .hubfake import HubFake, User
from .seeding import default_wg, new_task, private_org, reader

SHOWN = Path(__file__).resolve().parents[3] / "contracts/fixtures/api/org-billing.response/valid/shown.json"


def test_billing_of_an_org(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    wg = default_wg(hub, account)
    # before a price list is in force nothing is charged and nothing is blocked
    code, idle = tool.run("billing", "--org", org)
    assert code == 0, idle
    assert idle == {
        "ok": True,
        "org_id": org,
        "balance_micro_usd": 0,
        "exhausted": False,
        "billing_active": False,
        "price_list_version": None,
        "token_prices": [],
        "package_usd_per_hour": None,
        "mac_usd_per_hour": None,
        "mac_packages": None,
        "hourly": [],
        "credits": [],
        "days": [],
        "workgroups": [],
    }
    stored = billing(hub)
    stored.prices = copy.deepcopy(PRICES)
    stored.balances[org] = 12_340_000
    stored.credits[org] = [
        {
            "at": "2026-11-25T08:00:00.000Z",
            "kind": "referral",
            "amount_micro_usd": 300,
            "balance_micro_usd": 12_340_000,
            "reason": None,
            "actor": "hub",
            "referral": {"invite_ids": ["A" * 21 + "Q", 7]},
        },
        {"at": "2026-11-25T07:00:00.000Z", "kind": "referral", "referral": {"invite_ids": [7]}},
        {"at": "2026-11-25T06:00:00.000Z", "kind": "referral", "referral": "x"},
        {
            "at": "2026-11-24T08:00:00.000Z",
            "kind": "grant",
            "amount_micro_usd": 10_000_000,
            "balance_micro_usd": 12_340_000,
            "reason": "welcome",
            "actor": "operator",
        },
        {
            "at": "2026-11-21T08:00:00.000Z",
            "kind": "start",
            "amount_micro_usd": 2_340_000,
            "balance_micro_usd": 2_340_000,
            "reason": None,
            "actor": "hub",
        },
        {"at": 5, "kind": "grant"},
        "x",
    ]
    stored.days[org] = [{"day": "2026-11-24", **consumption(1200, 3400, 900, 60_000)}, {"day": 5}]
    stored.workgroups[org] = [{"wg_id": wg, **consumption(1200, 3400, 900, 60_000)}, {"wg_id": wg, "tokens": "x"}]
    code, shown = tool.run("billing", "--org", org)
    assert code == 0, shown
    assert (shown["balance_micro_usd"], shown["exhausted"], shown["billing_active"]) == (12_340_000, False, True)
    assert shown["price_list_version"] == 1
    # customer prices: the purchase price times the factor of the platform access, per VM hour without `default`
    assert shown["token_prices"] == [
        {"model": "claude-sonnet-5-5", "input_usd_per_million": 3.0, "output_usd_per_million": 15.0}
    ]
    assert shown["hourly"] == [
        {"size": "session", "usd_per_hour": 0.36},
        {"size": "standard", "usd_per_hour": 0.36},
        {"size": "large", "usd_per_hour": 0.72},
        {"size": "xlarge", "usd_per_hour": 1.44},
    ]
    assert [(row["kind"], row["reason"]) for row in shown["credits"]] == [
        ("referral", None),
        ("referral", None),
        ("referral", None),
        ("grant", "welcome"),
        ("start", None),
    ]
    # a referral credit names the invitations the hub sent (ADR-1104); malformed ones name none
    assert [row.get("referral_invite_ids") for row in shown["credits"][:3]] == [["A" * 21 + "Q"], None, None]
    assert "referral_invite_ids" not in shown["credits"][3]
    assert shown["days"] == [
        {"day": "2026-11-24", **consumption(1200, 3400, 900, 60_000), "total_micro_usd": 4600},
    ]
    assert [row["wg_id"] for row in shown["workgroups"]] == [wg]
    # the credit is used up
    stored.balances[org] = -5
    assert tool.run("billing", "--org", org)[1]["exhausted"] is True
    for argv in ((), ("--org", "x")):
        assert tool.run("billing", *argv)[1]["error"] == "invalid_argument", argv
    assert tool.run("billing", "--org", uuid7())[1]["hub_error"] == "not_found"


def test_customer_prices_the_web_leaves_out() -> None:
    """The customer prices are the hub's (`price_list.customer`); rows of another form are left out, as the web's
    `customerPrices` leaves them out."""
    no_runtime = {"package_usd_per_hour": None, "mac_usd_per_hour": None, "mac_packages": None}
    none: dict[str, Any] = {"token_prices": [], **no_runtime, "hourly": []}
    assert billing_module.customer_prices(None) == none
    assert billing_module.customer_prices({"tokens": {}, "hourly": "x"}) == none
    assert billing_module.customer_prices({"per_package_hour": "1.5", "mac_usd_per_hour": "x"}) == none
    assert billing_module.customer_prices({"per_package_hour": True, "mac_packages": 0}) == none
    assert billing_module.customer_prices({"mac_packages": 2.5}) == none
    customer = {
        "tokens": [
            {"model": "a", "input_usd_per_million": 2, "output_usd_per_million": 4},
            {"model": 5, "input_usd_per_million": 2, "output_usd_per_million": 4},
            {"model": "c", "input_usd_per_million": True, "output_usd_per_million": 1},
            {"model": "d", "input_usd_per_million": 1, "output_usd_per_million": "x"},
            "x",
        ],
        "hourly": [
            {"size": "standard", "usd_per_hour": 1},
            {"size": "large", "usd_per_hour": "x"},
            {"usd_per_hour": 1},
        ],
    }
    assert billing_module.customer_prices(customer) == {
        "token_prices": [{"model": "a", "input_usd_per_million": 2, "output_usd_per_million": 4}],
        **no_runtime,
        "hourly": [{"size": "standard", "usd_per_hour": 1}],
    }
    # the price list of the VM packages (owner rules of 2026-12-14): one runtime price per package and hour and the
    # hour of a dedicated Mac as the price of a number of packages - both derived by the hub and shown unchanged
    packages = {"tokens": [], "per_package_hour": 1.25, "mac_usd_per_hour": 8.75, "mac_packages": 7, "hourly": []}
    assert billing_module.customer_prices(packages) == {
        "token_prices": [],
        "package_usd_per_hour": 1.25,
        "mac_usd_per_hour": 8.75,
        "mac_packages": 7,
        "hourly": [],
    }
    assert billing_module.number(float("nan")) is None


def test_billing_shows_the_hub_figures_of_the_shared_fixture(tool: Tool, hub: HubFake, account: User) -> None:
    """The same data as the hub test and the web test (`contracts/fixtures/api/org-billing.response/valid/shown.json`):
    the tool prints the hub's customer prices and row totals unchanged."""
    shared = json.loads(SHOWN.read_text())
    org = private_org(hub, account)
    stored = billing(hub)
    stored.prices = shared["price_list"]["body"]
    stored.balances[org] = shared["balance_micro_usd"]
    stored.days[org] = shared["days"]
    stored.people[org] = shared["people"]
    shown = tool.run("billing", "--org", org)[1]
    customer = shared["price_list"]["customer"]
    assert shown["token_prices"] == customer["tokens"]
    assert shown["hourly"] == customer["hourly"]
    assert shown["days"] == shared["days"]
    assert shown["people"] == shared["people"]


def test_billing_answers_the_web_calls_malformed(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    path = ("GET", f"/v1/orgs/{org}/billing")
    good: dict[str, Any] = {
        "balance_micro_usd": 1,
        "exhausted": False,
        "billing_active": True,
        "price_list": "x",
        "credits": None,
    }
    for broken in ({**good, "balance_micro_usd": "1"}, {**good, "exhausted": None}, {**good, "billing_active": 1}):

        def served(body: Any, request: Any, broken: dict[str, Any] = broken) -> tuple[int, Any]:
            return 200, broken

        hub.hooks[path] = served
        assert tool.run("billing", "--org", org)[1]["reason"] == "response_invalid", broken
    hub.hooks[path] = lambda body, request: (200, good)
    shown = tool.run("billing", "--org", org)[1]
    assert (shown["price_list_version"], shown["credits"], shown["token_prices"]) == (None, [], [])


def test_task_charges(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    task = new_task(tool, default_wg(hub, account))
    code, empty = tool.run("task", "charges", "--task", task)
    assert code == 0, empty
    url = f"{hub.origin}/o/{private_org(hub, account)}/t/{task}"  # the task's page (`agent_platform.weblinks`)
    assert empty == {"ok": True, "task_id": task, "url": url, "total_micro_usd": 0, "sessions": []}
    first, second = add_session(hub, task), add_session(hub, task)
    billing(hub).charges[task] = [
        {"session_id": first, **consumption(1000, 2000, 500, 30_000)},
        {"session_id": second, **consumption(5, 0, 3, 0)},
        {"session_id": 7, **consumption(1, 1, 1, 1)},
    ]
    shown = tool.run("task", "charges", "--task", task)[1]
    assert shown["total_micro_usd"] == 3007
    assert [(row["session_id"], row["total_micro_usd"]) for row in shown["sessions"]] == [(first, 3000), (second, 5)]
    assert shown["sessions"][0]["runtime_ms"] == 30_000
    # unknown, malformed and foreign IDs alike
    assert tool.run("task", "charges", "--task", "x")[1]["error"] == "invalid_argument"
    assert tool.run("task", "charges", "--task", uuid7())[1]["hub_error"] == "not_found"
    other, _bob, _org, _wg = reader(tool, hub, tmp_path)
    assert other.run("task", "charges", "--task", task)[1]["hub_error"] == "not_found"
    hub.hooks[("GET", f"/v1/tasks/{task}/charges")] = lambda body, request: (200, {"sessions": []})
    assert tool.run("task", "charges", "--task", task)[1]["reason"] == "response_invalid"


def test_consumption_per_person(tool: Tool, hub: HubFake, account: User) -> None:
    """`people` of ADR-083 section 2: shown when the hub sends it, rows of another form left out."""
    org = private_org(hub, account)
    task = new_task(tool, default_wg(hub, account))
    rows: list[Any] = [
        {"user_id": account.id, **consumption(1000, 200, 50, 1000)},
        {"user_id": None, **consumption(5, 0, 3, 0)},
        {"user_id": 7, **consumption(1, 1, 1, 1)},
        {"user_id": account.id, "tokens": "x"},
        "x",
    ]
    expected = [
        {"user_id": account.id, **consumption(1000, 200, 50, 1000), "total_micro_usd": 1200},
        {"user_id": None, **consumption(5, 0, 3, 0), "total_micro_usd": 5},
    ]
    billing(hub).people[org] = rows
    billing(hub).people[task] = rows
    assert tool.run("billing", "--org", org)[1]["people"] == expected
    assert tool.run("task", "charges", "--task", task)[1]["people"] == expected
    billing(hub).people[task] = []
    assert tool.run("task", "charges", "--task", task)[1]["people"] == []
    hub.hooks[("GET", f"/v1/tasks/{task}/charges")] = lambda body, request: (
        200,
        {"sessions": [], "total_micro_usd": 0, "people": "x"},
    )
    assert "people" not in tool.run("task", "charges", "--task", task)[1]
