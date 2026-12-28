"""`costs value` and `costs value-settings` (ADR-1164 section 7, 03-api.md section 4.11b) against the hub double: the
feature switch `ai_value` asked first and independent of `cost_monitoring`, the period options and orders passed to the
hub unchanged, the hub's answer printed as it is with the labels, the display-only USD headline, the member names and
the subscription titles, the exact money of the settings, and every refusal and malformed answer."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

import pytest

from agent_platform import aivalue, subaddresses
from agent_platform.account import Account
from agent_platform.errors import NEXT, NEXT_FOR_REASON, PlatformError
from agent_runner.crypto.ids import uuid7
from tests.platform.contracts.harness import CONTRACTS, Contracts

from .conftest import Tool
from .hubfake import HubFake, Json, Request, User
from .seeding import private_org, reader

ON = {"work_management": True, "ai_value": True}
FIXTURES = CONTRACTS / "fixtures" / "api"
SCHEMAS = Contracts.load()
LABELS = {
    "api": "API value (the tokens at API list prices)",
    "subscription": "Subscription value (the subscription cost spread over the tokens)",
}
ADDED = ("ok", "labels", "headline", "tasks", "people", "subscriptions")
"""The keys the tool adds or extends; every other key of the answer passes unchanged."""


def fixture(kind: str, name: str, **changes: Any) -> dict[str, Any]:
    found: dict[str, Any] = json.loads((FIXTURES / kind / "valid" / f"{name}.json").read_text())
    return {**found, **changes}


def answer_of(org: str, name: str = "admin") -> dict[str, Any]:
    return fixture("org-costs-value.response", name, org_id=org)


def settings_of(org: str, name: str = "basic") -> dict[str, Any]:
    return fixture("org-costs-value-settings-put.response", name, org_id=org)


class Route:
    """A route of the hub double: the answers in order (the last one again), the queries and bodies it got."""

    def __init__(self, hub: HubFake, method: str, path: str, *answers: tuple[int, Json]) -> None:
        self.answers = list(answers)
        self.queries: list[dict[str, str]] = []
        self.bodies: list[Any] = []
        hub.hooks[(method, path)] = self

    def __call__(self, body: Any, request: Request) -> tuple[int, Json]:
        self.queries.append(dict(request.query))
        self.bodies.append(body)
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


def value_route(hub: HubFake, org: str, *answers: tuple[int, Json]) -> Route:
    return Route(hub, "GET", f"/v1/orgs/{org}/costs/value", *answers)


def settings_route(hub: HubFake, org: str, *answers: tuple[int, Json]) -> Route:
    return Route(hub, "PUT", f"/v1/orgs/{org}/costs/value/settings", *answers)


def stored_of(org: str, name: str = "basic") -> dict[str, Any]:
    return fixture("org-costs-value-settings.response", name, org_id=org)


def stored_route(hub: HubFake, org: str, *answers: tuple[int, Json]) -> Route:
    return Route(hub, "GET", f"/v1/orgs/{org}/costs/value/settings", *answers)


@pytest.fixture
def on(hub: HubFake) -> HubFake:
    hub.features = dict(ON)
    return hub


def paths(hub: HubFake, start: int) -> list[str]:
    return [request.path for request in hub.requests[start:]]


def unchanged(shown: dict[str, Any], answer: dict[str, Any]) -> None:
    """The hub's answer passes as it is besides the tool's additions."""
    assert {k: v for k, v in shown.items() if k not in ADDED} == {k: v for k, v in answer.items() if k not in ADDED}
    assert [{k: v for k, v in r.items() if k != "responsible"} for r in shown["tasks"]] == answer["tasks"]
    assert [{k: v for k, v in r.items() if k != "name"} for r in shown["people"]] == answer["people"]
    if "subscriptions" in answer:
        added = ("title", "owner_name")
        rows = [{k: v for k, v in r.items() if k not in added} for r in shown["subscriptions"]]
        assert rows == answer["subscriptions"]
    else:
        assert "subscriptions" not in shown


# --- costs value ---


@pytest.mark.usefixtures("account")
@pytest.mark.parametrize("command", ["value", "value-settings"])
def test_a_subscription_the_own_list_does_not_hold_is_named_by_the_address_of_its_row(
    tool: Tool, on: HubFake, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    """ADR-1892 section 6d: every subscription shows its address; the hub's sealed form is not printed."""
    _bob_tool, _bob, org, _wg = reader(tool, on, tmp_path)
    monkeypatch.setattr(subaddresses.Opener, "open", lambda *_args: "seat@example.com")
    if command == "value":
        answer = answer_of(org, "subscription-addresses")
        value_route(on, org, (200, copy.deepcopy(answer)))
        key = "subscriptions"
    else:
        answer = stored_of(org, "assignment-address")
        stored_route(on, org, (200, copy.deepcopy(answer)))
        key = "assignments"
    code, shown = tool.run("costs", command, "--org", org)
    assert code == 0, shown
    assert [row["title"] for row in shown[key]][:1] == ["seat@example.com"]
    assert all("address" not in row for row in shown[key])
    # one that does not open here is named by its ID
    monkeypatch.setattr(subaddresses.Opener, "open", lambda *_args: None)
    shown = tool.run("costs", command, "--org", org)[1]
    assert [row["title"] for row in shown[key]] == [row["subscription_id"] for row in answer[key]]


def test_value_prints_the_hub_answer_with_labels_names_and_headline(
    tool: Tool, on: HubFake, account: User, tmp_path: Path
) -> None:
    _bob_tool, bob, org, _wg = reader(tool, on, tmp_path)
    answer = answer_of(org)
    stranger = answer["people"][1]["user_id"]
    answer["people"][0]["user_id"] = answer["tasks"][0]["responsible_id"] = bob.id
    answer["subscriptions"][0]["owner_id"] = bob.id
    assert (answer["subscriptions"][1]["owner_id"], answer["subscriptions"][1]["pool"]) == (None, True)
    route = value_route(on, org, (200, copy.deepcopy(answer)))
    seen = len(on.requests)
    code, shown = tool.run("costs", "value", "--org", org, "--period", "7d")
    assert code == 0, shown
    # the feature is asked first, then the route once
    asked = paths(on, seen)
    assert asked.count(f"/v1/orgs/{org}/costs/value") == 1
    assert "/v1/config" in asked[: asked.index(f"/v1/orgs/{org}/costs/value")]
    assert route.queries == [{"period": "7d"}]
    assert shown["labels"] == LABELS
    assert shown["headline"] == {
        "api": f"{LABELS['api']}: USD 90.00",
        "subscription": f"{LABELS['subscription']}: USD 60.00",
    }
    unchanged(shown, answer)
    assert [row["name"] for row in shown["people"]] == ["Bob", None]
    assert stranger == shown["people"][1]["user_id"]
    assert [row["responsible"] for row in shown["tasks"]] == ["Bob", None]
    # one the reader's own list does not hold is named by its ID (ADR-1892 section 6d)
    assert [row["title"] for row in shown["subscriptions"]] == [r["subscription_id"] for r in answer["subscriptions"]]
    # the owner named from the member list; the pool's subscription has none
    assert [row["owner_name"] for row in shown["subscriptions"]] == ["Bob", None]
    assert "view_only_not_counted" in shown["assumptions"]
    # the hub's figures, never the tool's
    assert (shown["factor"], shown["totals"], shown["tiers"]) == (1.5, answer["totals"], answer["tiers"])
    assert shown["factor_reason"] is None


def test_the_organization_is_named_as_the_owner_of_its_own_records(
    tool: Tool, on: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A record of either program the organization itself holds (`owner_id` is its ID) has the organization's name, in
    the overview, the stored settings and after a write; none while the names cannot be read."""
    _bob_tool, bob, org, _wg = reader(tool, on, tmp_path)
    kinds = {
        "subscriptions": answer_of(org, "both-programs"),
        "assignments": stored_of(org, "both-programs"),
        "written": settings_of(org, "both-programs"),
    }
    for key, answer in kinds.items():
        for row in answer["subscriptions" if key == "subscriptions" else "assignments"]:
            row["owner_id"] = org
    value_route(on, org, (200, kinds["subscriptions"]))
    stored_route(on, org, (200, kinds["assignments"]))
    settings_route(on, org, (200, kinds["written"]))

    def owners() -> list[list[str | None]]:
        shown = tool.run("costs", "value", "--org", org)[1]["subscriptions"]
        stored = tool.run("costs", "value-settings", "--org", org)[1]["assignments"]
        written = tool.run("costs", "value-settings", "--org", org, "--price", "pro=20")[1]["assignments"]
        return [[row["owner_name"] for row in rows] for rows in (shown, stored, written)]

    assert owners() == [["Acme", "Acme"]] * 3
    # beside it a member's record keeps the member's name
    kinds["subscriptions"]["subscriptions"][0]["owner_id"] = bob.id
    assert owners()[0] == ["Bob", "Acme"]

    def refused(self: Account, org: str) -> Any:
        raise PlatformError("hub_refused")

    monkeypatch.setattr(Account, "names", refused)
    assert owners() == [[None, None]] * 3


def test_value_passes_every_option(tool: Tool, on: HubFake, account: User) -> None:
    org = private_org(on, account)
    route = value_route(on, org, (200, answer_of(org)))
    code, shown = tool.run(
        "costs",
        "value",
        "--org",
        org,
        "--period",
        "range",
        "--from",
        "2026-12-01T00:00:00Z",
        "--to",
        "2026-12-08T01:30:00.1234+01:00",
        "--bucket",
        "hour",
        "--tz",
        "Europe/Zurich",
        "--all-people",
        "--all-tasks",
        "--tasks-sort",
        "number_asc",
        "--people-sort",
        "tasks_desc",
        "--models-sort",
        "subscription_asc",
    )
    assert code == 0, shown
    assert route.queries == [
        {
            "period": "range",
            "from": "2026-12-01T00:00:00.000Z",
            "to": "2026-12-08T00:30:00.123Z",
            "bucket": "hour",
            "tz": "Europe/Zurich",
            "people": "all",
            "tasks": "all",
            "tasks_sort": "number_asc",
            "people_sort": "tasks_desc",
            "models_sort": "subscription_asc",
        }
    ]
    # without options the hub's defaults apply: no query at all
    assert tool.run("costs", "value", "--org", org)[0] == 0
    assert route.queries[-1] == {}
    for period in ("today", "7d", "30d"):
        assert tool.run("costs", "value", "--org", org, "--period", period, "--bucket", "day")[0] == 0
        assert route.queries[-1] == {"period": period, "bucket": "day"}
    for sort in aivalue.TASK_SORTS:
        assert tool.run("costs", "value", "--org", org, "--tasks-sort", sort)[0] == 0
    for sort in aivalue.PEOPLE_SORTS:
        assert tool.run("costs", "value", "--org", org, "--people-sort", sort)[0] == 0
    for sort in aivalue.MODEL_SORTS:
        assert tool.run("costs", "value", "--org", org, "--models-sort", sort)[0] == 0
    for query in route.queries:
        SCHEMAS.validate("api/org-costs-value.request.json", query)


@pytest.mark.parametrize("name", ["admin", "both-programs", "member-without-subscriptions", "truncated", "no-tokens"])
def test_value_of_the_shared_fixtures(tool: Tool, on: HubFake, account: User, name: str) -> None:
    """The hub's answers of `contracts/fixtures/api/org-costs-value.response/valid` pass unchanged besides the tool's
    additions: a member's answer gets no `subscriptions`, a cut list keeps its flags, an empty span its nulls."""
    org = private_org(on, account)
    answer = answer_of(org, name)
    value_route(on, org, (200, copy.deepcopy(answer)))
    code, shown = tool.run("costs", "value", "--org", org)
    assert code == 0, shown
    unchanged(shown, answer)
    for flag in ("tasks_truncated", "people_truncated", "models_truncated", "subscriptions_truncated"):
        assert shown.get(flag) == answer.get(flag)


def test_value_of_an_empty_period_and_empty_lists(tool: Tool, on: HubFake, account: User) -> None:
    org = private_org(on, account)
    answer = answer_of(org, "no-tokens")
    assert (answer["tasks"], answer["people"]) == ([], [])
    value_route(on, org, (200, answer))
    shown = tool.run("costs", "value", "--org", org, "--period", "today")[1]
    # no factor, and the hub's reason for it as it came
    assert (shown["tasks"], shown["people"], shown["factor"]) == ([], [], None)
    assert shown["factor_reason"] == "no_subscriptions"
    assert shown["api"]["per_million_micro_usd"] is None
    assert shown["headline"] == {
        "api": f"{LABELS['api']}: USD 0.00",
        "subscription": f"{LABELS['subscription']}: USD 0.00",
    }


def test_member_names_that_cannot_be_read_name_nobody(
    tool: Tool, on: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    org = private_org(on, account)
    answer = answer_of(org)
    answer["people"][0]["user_id"] = account.id
    value_route(on, org, (200, answer))

    def refused(self: Account, org: str) -> Any:
        raise PlatformError("hub_refused")

    monkeypatch.setattr(Account, "names", refused)
    shown = tool.run("costs", "value", "--org", org)[1]
    assert (shown["people"][0]["name"], shown["tasks"][0]["responsible"]) == (None, None)


def test_value_answers_of_another_form_are_invalid(tool: Tool, on: HubFake, account: User) -> None:
    org = private_org(on, account)
    good = answer_of(org)
    broken = [
        {**good, "org_id": uuid7()},
        {**good, "totals": None},
        {**good, "api": None},
        {**good, "subscription": {**good["subscription"], "value_micro_usd": "1"}},
        {**good, "api": {**good["api"], "value_micro_usd": True}},
        {**good, "tasks": None},
        {**good, "people": ["x"]},
        {**good, "models": {}},
        {**good, "subscriptions": [1]},
    ]
    for answer in broken:
        value_route(on, org, (200, answer))
        assert tool.run("costs", "value", "--org", org)[1].get("reason") == "response_invalid", answer
    # a subscription without an ID gets no title (the tool never makes one up)
    value_route(on, org, (200, {**good, "subscriptions": [{"tier": None}]}))
    shown = tool.run("costs", "value", "--org", org)[1]
    assert shown["subscriptions"] == [{"tier": None, "title": None, "owner_name": None}]


def test_refusals_of_the_value_route(tool: Tool, on: HubFake, account: User) -> None:
    org = private_org(on, account)
    # no member of the organization, or an unknown one: not_found alike (the double has no route without a hook)
    assert tool.run("costs", "value", "--org", uuid7())[1]["hub_error"] == "not_found"
    value_route(on, org, (400, {"error": "request_invalid", "detail": {"pointers": ["/to"]}}))
    shown = tool.run("costs", "value", "--org", org, "--period", "range", "--to", "2027-01-01T00:00:00Z")[1]
    assert (shown["ok"], shown["error"], shown.get("hub_error")) == (False, "hub_refused", "request_invalid"), shown


# --- costs value-settings ---


def test_settings_send_exact_micro_usd_and_print_the_hub_answer(
    tool: Tool, on: HubFake, account: User, tmp_path: Path
) -> None:
    _bob_tool, bob, org, _wg = reader(tool, on, tmp_path)
    answer = settings_of(org)
    answer["prices"][0]["set_by"] = answer["assignments"][0]["owner_id"] = bob.id
    route = settings_route(on, org, (200, copy.deepcopy(answer)))
    subscription, other = uuid7(), uuid7()
    seen = len(on.requests)
    code, shown = tool.run(
        "costs",
        "value-settings",
        "--org",
        org,
        "--price",
        "max_20x=200",
        "--price",
        "pro=19.99",
        "--price",
        "max_5x=0.000001",
        "--price",
        "team_standard=1000000.123456",
        "--price",
        "team_premium=none",
        "--price",
        "enterprise=0",
        "--tier",
        f"{subscription}=max_20x",
        "--tier",
        f"{other}=none",
    )
    assert code == 0, shown
    asked = paths(on, seen)
    assert "/v1/config" in asked[: asked.index(f"/v1/orgs/{org}/costs/value/settings")]
    assert route.bodies == [
        {
            "prices": [
                {"tier": "max_20x", "monthly_price_micro_usd": 200_000_000},
                {"tier": "pro", "monthly_price_micro_usd": 19_990_000},
                {"tier": "max_5x", "monthly_price_micro_usd": 1},
                {"tier": "team_standard", "monthly_price_micro_usd": 1_000_000_123_456},
                {"tier": "team_premium", "monthly_price_micro_usd": None},
                {"tier": "enterprise", "monthly_price_micro_usd": 0},
            ],
            "assignments": [
                {"subscription_id": subscription, "tier": "max_20x"},
                {"subscription_id": other, "tier": None},
            ],
        }
    ]
    # the hub's answer as it is, with the names of the member list and the subscription titles
    assert {k: v for k, v in shown.items() if k not in ("ok", "prices", "assignments")} == {
        k: v for k, v in answer.items() if k not in ("prices", "assignments")
    }
    assert [{k: v for k, v in r.items() if k != "set_by_name"} for r in shown["prices"]] == answer["prices"]
    assert [row["set_by_name"] for row in shown["prices"]] == ["Bob", None]
    assert shown["assignments"] == [
        {**answer["assignments"][0], "title": answer["assignments"][0]["subscription_id"], "owner_name": "Bob"}
        | {"set_by_name": None}
    ]


@pytest.mark.parametrize("name", ["prices", "assignments", "both", "both-programs", "at-the-cap"])
def test_settings_of_the_shared_fixtures(tool: Tool, on: HubFake, account: User, name: str) -> None:
    """The bodies of `contracts/fixtures/api/org-costs-value-settings-put.request/valid` come from the options, and
    the hub's answers pass unchanged (also one with nothing stored)."""
    org = private_org(on, account)
    wanted = fixture("org-costs-value-settings-put.request", name)
    argv: list[str] = []
    for row in wanted.get("prices", []):
        micro = row["monthly_price_micro_usd"]
        text = "none" if micro is None else f"{micro // 1_000_000}.{micro % 1_000_000:06d}"
        argv += ["--price", f"{row['tier']}={text}"]
    for row in wanted.get("assignments", []):
        argv += ["--tier", f"{row['subscription_id']}={row['tier'] or 'none'}"]
    for reply in ("basic", "both-programs", "nothing-stored", "record-gone"):
        answer = settings_of(org, reply)
        route = settings_route(on, org, (200, copy.deepcopy(answer)))
        code, shown = tool.run("costs", "value-settings", "--org", org, *argv)
        assert code == 0, shown
        assert route.bodies == [wanted]
        SCHEMAS.validate("api/org-costs-value-settings-put.request.json", route.bodies[0])
        assert shown["written"] == answer["written"]
        assert len(shown["prices"]) == len(answer["prices"])
        # an owner who is no active member of the organization or a record that is gone: no owner, no name
        added = ("title", "owner_name", "set_by_name")
        assert [{k: v for k, v in r.items() if k not in added} for r in shown["assignments"]] == answer["assignments"]
        assert all(row["owner_name"] is None for row in shown["assignments"])


@pytest.mark.parametrize(
    "argv",
    [
        ("--price", "pro"),
        ("--price", "=20"),
        ("--price", "pro="),
        ("--price", "pro=20.1234567"),  # a seventh decimal
        ("--price", "pro=-1"),
        ("--price", "pro=+1"),
        ("--price", "pro=1e3"),
        ("--price", "pro=1,5"),
        ("--price", "pro=.5"),
        ("--price", "pro=5."),
        ("--price", "pro=12345678901234"),  # beyond any bound of the hub
        ("--price", "pro=None"),
        ("--price", "pro=20", "--price", "pro=30"),
        ("--tier", "x=pro"),
        ("--tier", "pro"),
        ("--tier", "{sub}=pro", "--tier", "{sub}=none"),
    ],
)
def test_settings_out_of_form_send_nothing(tool: Tool, on: HubFake, account: User, argv: tuple[str, ...]) -> None:
    org, sub = private_org(on, account), uuid7()
    route = settings_route(on, org, (200, settings_of(org)))
    seen = len(on.requests)
    code, shown = tool.run("costs", "value-settings", "--org", org, *(word.replace("{sub}", sub) for word in argv))
    assert code != 0
    assert (shown["error"], shown["reason"]) == ("invalid_argument", "ai_value_setting_invalid"), shown
    assert shown["next"] == NEXT_FOR_REASON[("invalid_argument", "ai_value_setting_invalid")]
    assert shown["option"] == " ".join(argv[-2:]).replace("{sub}", sub)
    # refused before the hub is asked anything
    assert route.bodies == []
    assert "/v1/config" not in paths(on, seen)


def test_an_unknown_tier_and_an_uncounted_subscription_are_refused_by_the_hub(
    tool: Tool, on: HubFake, account: User
) -> None:
    org, sub = private_org(on, account), uuid7()
    pointers = ["/prices/1/tier", "/assignments/0/subscription_id"]
    invalid = {"error": "request_invalid", "detail": {"pointers": pointers}}
    route = settings_route(on, org, (400, invalid))
    argv = ("--price", "pro=20", "--price", "gold=30", "--tier", f"{sub}=platinum")
    code, shown = tool.run("costs", "value-settings", "--org", org, *argv)
    assert code != 0
    # the tool holds no copy of the tier list: an unknown tier reaches the hub, which refuses it
    assert route.bodies[0]["prices"][1] == {"tier": "gold", "monthly_price_micro_usd": 30_000_000}
    assert route.bodies[0]["assignments"] == [{"subscription_id": sub, "tier": "platinum"}]
    assert shown == {
        "ok": False,
        "error": "hub_refused",
        "next": NEXT_FOR_REASON[("hub_refused", "ai_value_setting_refused")],
        "hub_error": "request_invalid",
        "status": 400,
        "reason": "ai_value_setting_refused",
        "pointers": pointers,
        "options": ["--price gold=30", f"--tier {sub}=platinum"],
    }
    # a pointer to a whole entry, and one the tool cannot place
    settings_route(on, org, (400, {"error": "request_invalid", "detail": {"pointers": ["/prices/0", "/x", 5]}}))
    shown = tool.run("costs", "value-settings", "--org", org, *argv)[1]
    assert (shown["reason"], shown["options"]) == ("ai_value_setting_refused", ["--price pro=20"])


def test_the_help_the_refusal_and_the_guide_name_every_tier_of_the_contract() -> None:
    """The tiers of both providers, as the contract lists them."""
    schema = json.loads((CONTRACTS / "api" / "org-costs-value.response.json").read_text())
    tiers = schema["$defs"]["tier"]["enum"]
    guide = (Path(aivalue.__file__).with_name("guide.md")).read_text(encoding="utf-8")
    source = Path(aivalue.__file__).read_text(encoding="utf-8")
    refusal = NEXT_FOR_REASON[("hub_refused", "ai_value_setting_refused")]
    for tier in tiers:
        assert f"`{tier}`" in guide
        assert re.search(rf"\b{tier}\b", refusal)
        assert re.search(rf"\b{tier}\b", source)


def test_other_refusals_of_the_settings_route(tool: Tool, on: HubFake, account: User) -> None:
    org = private_org(on, account)
    argv = ("--price", "pro=20")
    settings_route(on, org, (403, {"error": "forbidden"}))
    shown = tool.run("costs", "value-settings", "--org", org, *argv)[1]
    assert (shown["error"], shown["hub_error"], shown["status"]) == ("not_admin", "forbidden", 403)
    assert shown["next"] == NEXT["not_admin"]
    # a 400 without pointers, and another refusal, stay as they came
    for status, body in ((400, {"error": "request_invalid"}), (409, {"error": "conflict"})):
        settings_route(on, org, (status, body))
        shown = tool.run("costs", "value-settings", "--org", org, *argv)[1]
        assert (shown["error"], shown["hub_error"], shown.get("reason")) == ("hub_refused", body["error"], None)
    # an unknown organization
    assert tool.run("costs", "value-settings", "--org", uuid7(), *argv)[1]["hub_error"] == "not_found"


def test_settings_answers_of_another_form_are_invalid(tool: Tool, on: HubFake, account: User) -> None:
    org = private_org(on, account)
    good = settings_of(org)
    for answer in (
        {**good, "org_id": uuid7()},
        {**good, "written": None},
        {**good, "prices": None},
        {**good, "assignments": ["x"]},
    ):
        settings_route(on, org, (200, answer))
        shown = tool.run("costs", "value-settings", "--org", org, "--price", "pro=20")[1]
        assert shown.get("reason") == "response_invalid", answer


# --- costs value-settings without options: the stored settings ---


def test_settings_without_options_read_the_stored_settings(
    tool: Tool, on: HubFake, account: User, tmp_path: Path
) -> None:
    _bob_tool, bob, org, _wg = reader(tool, on, tmp_path)
    answer = stored_of(org)
    answer["prices"][0]["set_by"] = answer["assignments"][0]["owner_id"] = bob.id
    route = stored_route(on, org, (200, copy.deepcopy(answer)))
    written = settings_route(on, org, (200, settings_of(org)))
    seen = len(on.requests)
    code, shown = tool.run("costs", "value-settings", "--org", org)
    assert code == 0, shown
    # the switch first, then one read, no write
    asked = paths(on, seen)
    assert "/v1/config" in asked[: asked.index(f"/v1/orgs/{org}/costs/value/settings")]
    assert (route.queries, route.bodies, written.bodies) == ([{}], [None], [])
    SCHEMAS.validate("api/org-costs-value-settings.request.json", route.queries[0])
    # the hub's answer as it is (no `written`), with names and titles as after a write
    assert "written" not in shown
    assert {k: v for k, v in shown.items() if k not in ("ok", "prices", "assignments")} == {
        k: v for k, v in answer.items() if k not in ("prices", "assignments")
    }
    assert [row["set_by_name"] for row in shown["prices"]] == ["Bob", None]
    assert [{k: v for k, v in r.items() if k != "set_by_name"} for r in shown["prices"]] == answer["prices"]
    assert shown["assignments"] == [
        {**answer["assignments"][0], "title": answer["assignments"][0]["subscription_id"], "owner_name": "Bob"}
        | {"set_by_name": None}
    ]


def test_settings_read_of_an_organization_with_nothing_stored(tool: Tool, on: HubFake, account: User) -> None:
    org = private_org(on, account)
    stored_route(on, org, (200, stored_of(org, "empty")))
    code, shown = tool.run("costs", "value-settings", "--org", org)
    assert code == 0, shown
    assert (shown["prices"], shown["assignments"]) == ([], [])


def test_settings_read_refusals_and_answers_of_another_form(tool: Tool, on: HubFake, account: User) -> None:
    org = private_org(on, account)
    stored_route(on, org, (403, {"error": "forbidden"}))
    shown = tool.run("costs", "value-settings", "--org", org)[1]
    assert (shown["error"], shown["hub_error"], shown["status"]) == ("not_admin", "forbidden", 403)
    stored_route(on, org, (400, {"error": "request_invalid", "detail": {"pointers": ["/x"]}}))
    shown = tool.run("costs", "value-settings", "--org", org)[1]
    assert (shown["reason"], shown["options"]) == ("ai_value_setting_refused", [])
    assert tool.run("costs", "value-settings", "--org", uuid7())[1]["hub_error"] == "not_found"
    good = stored_of(org)
    for answer in ({**good, "org_id": uuid7()}, {**good, "prices": None}, {**good, "assignments": [1]}):
        stored_route(on, org, (200, answer))
        assert tool.run("costs", "value-settings", "--org", org)[1].get("reason") == "response_invalid", answer


# --- the switch ---


@pytest.mark.parametrize(
    "features",
    [
        {"ai_value": False},
        None,
        {"work_management": True, "cost_monitoring": True},
        {"ai_value": "true"},
        ["ai_value"],
    ],
    ids=["off", "older-hub", "only-cost-monitoring", "text", "no-object"],
)
def test_off_ends_with_ai_value_off_before_any_request_of_the_feature(
    tool: Tool, hub: HubFake, account: User, features: Any
) -> None:
    org = private_org(hub, account)
    if isinstance(features, list):
        hub.override("r_config", lambda request, body: (200, {"features": features}))
    else:
        hub.features = features
    seen = len(hub.requests)
    for argv in (
        ("value", "--org", org),
        ("value-settings", "--org", org, "--price", "pro=20"),
        ("value-settings", "--org", org),
    ):
        code, shown = tool.run("costs", *argv)
        assert code != 0
        assert shown == {
            "ok": False,
            "error": "hub_refused",
            "reason": "ai_value_off",
            "next": NEXT_FOR_REASON[("hub_refused", "ai_value_off")],
        }
    assert str(shown["next"]).startswith("The AI value overview is switched off on this hub")
    assert "`agent-platform costs overview --org <org_id>`" in str(shown["next"])
    asked = paths(hub, seen)
    assert asked.count("/v1/config") == 3
    assert [path for path in asked if "/costs" in path] == []


def test_the_switch_is_its_own_and_not_cost_monitoring(tool: Tool, hub: HubFake, account: User) -> None:
    """With `ai_value` on and `cost_monitoring` off, `costs value` runs and `costs overview` is off."""
    org = private_org(hub, account)
    hub.features = {"ai_value": True, "cost_monitoring": False}
    value_route(hub, org, (200, answer_of(org)))
    assert tool.run("costs", "value", "--org", org)[0] == 0
    assert tool.run("costs", "overview", "--org", org)[1]["reason"] == "cost_monitoring_off"


def test_a_hub_that_cannot_be_asked_is_not_switched_off(tool: Tool, hub: HubFake, account: User) -> None:
    hub.override("r_config", lambda request, body: (503, {"error": "unavailable"}))
    org = private_org(hub, account)
    for argv in (
        ("value", "--org", org),
        ("value-settings", "--org", org, "--price", "pro=1"),
        ("value-settings", "--org", org),
    ):
        shown = tool.run("costs", *argv)[1]
        assert (shown["error"], shown.get("hub_error"), shown.get("reason")) == ("hub_refused", "unavailable", None)


@pytest.mark.parametrize(
    "argv",
    [
        ("value", "--org", "x"),
        ("value",),
        ("value", "--org", "{org}", "--period", "week"),
        ("value", "--org", "{org}", "--bucket", "minute"),
        ("value", "--org", "{org}", "--period", "range", "--from", "2026-12-01T00:00:00"),
        ("value", "--org", "{org}", "--period", "range", "--to", "soon"),
        ("value", "--org", "{org}", "--tasks-sort", "computed_desc"),
        ("value", "--org", "{org}", "--tasks-sort", "tasks_desc"),
        ("value", "--org", "{org}", "--people-sort", "number_asc"),
        ("value", "--org", "{org}", "--models-sort", "number_desc"),
        ("value-settings", "--org", "x", "--price", "pro=1"),
        ("value-settings", "--price", "pro=1"),
        ("value-settings", "--org", "x"),
        ("value-settings",),
    ],
)
def test_invalid_arguments(tool: Tool, on: HubFake, account: User, argv: tuple[str, ...]) -> None:
    org = private_org(on, account)
    shown = tool.run("costs", *(word.replace("{org}", org) for word in argv))[1]
    assert shown["error"] == "invalid_argument", shown


def test_the_guide_examples_reach_the_hub_in_its_form(tool: Tool, on: HubFake, account: User) -> None:
    """Every `costs value` example of the guide runs, and what it sends is a request of the contract."""
    org = private_org(on, account)
    value = value_route(on, org, (200, answer_of(org)))
    settings = settings_route(on, org, (200, settings_of(org)))
    stored = stored_route(on, org, (200, stored_of(org)))
    guide = (Path(aivalue.__file__).with_name("guide.md")).read_text(encoding="utf-8")
    examples = [
        line.split("#")[0].split()
        for line in guide.splitlines()
        if line.startswith(("agent-platform costs value ", "agent-platform costs value-settings "))
    ]
    assert len(examples) >= 4
    subscription = uuid7()
    for words in examples:
        argv = [word.replace("<org_id>", org).replace("<subscription_id>", subscription) for word in words[1:]]
        code, shown = tool.run(*argv)
        assert code == 0, (argv, shown)
    assert len(value.queries) >= 2
    assert settings.bodies
    assert stored.queries == [{}]
    for query in value.queries:
        SCHEMAS.validate("api/org-costs-value.request.json", query)
    for body in settings.bodies:
        SCHEMAS.validate("api/org-costs-value-settings-put.request.json", body)


# --- units ---


def test_money_is_exact() -> None:
    assert [aivalue.micro_usd(text) for text in ("0", "20", "19.99", "0.000001", "1000000", "0.1", "none")] == [
        0,
        20_000_000,
        19_990_000,
        1,
        1_000_000_000_000,
        100_000,
        None,
    ]
    # no float on the way: a value a binary float cannot hold stays exact
    assert aivalue.micro_usd("9999999999999.999999") == 9_999_999_999_999_999_999
    for text in ("", "1.0000001", "-1", "1e6", "0x10", " 1", "1 ", "NONE", "inf", "nan", "١٢"):
        with pytest.raises(ValueError, match="no amount in USD"):
            aivalue.micro_usd(text)


def test_the_refusal_names_no_detail_of_the_hub() -> None:
    refusal = aivalue.switched_off()
    assert (refusal.code, refusal.fields, refusal.detail) == ("hub_refused", {"reason": "ai_value_off"}, {})
