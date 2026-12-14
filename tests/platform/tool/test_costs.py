"""`costs overview` and `costs person` (ADR-1010 section 7, 03-api.md section 4.11b) against the hub double: the
feature switch `cost_monitoring` asked first, the period options passed to the hub unchanged, the hub's answer printed
as it is with the labels of the two kinds of cost, the display-only USD headline and the member names, the page cursor
of a person's tasks, and every refusal and malformed answer."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from agent_platform import costs
from agent_platform.account import Account
from agent_platform.errors import NEXT, NEXT_FOR_REASON, PlatformError
from agent_runner.crypto.ids import uuid7
from tests.platform.contracts.harness import CONTRACTS, Contracts

from .conftest import Tool
from .hubfake import HubFake, Json, Request, User
from .seeding import private_org, reader

ON = {"work_management": True, "cost_monitoring": True}
LABELS = {"real": "Real costs (charged)", "computed": "Computed costs (equivalent at market prices)"}
TYPES = ("tokens", "vcpu", "memory", "disk", "mac", "egress")
FIXTURES = CONTRACTS / "fixtures" / "api"
SCHEMAS = Contracts.load()


def totals(real: int, computed: int) -> dict[str, Any]:
    return {
        "real_micro_usd": real,
        "computed_micro_usd": computed,
        "real": {"tokens_micro_usd": real, "runtime_micro_usd": 0},
        "computed": {**{f"{name}_micro_usd": 0 for name in TYPES}, "tokens_micro_usd": computed, "spread_micro_usd": 0},
        "held_ms": 3_600_000,
        "tokens": 1200,
        "unpriced": [],
    }


def head(org: str, period: str = "7d") -> dict[str, Any]:
    return {
        "org_id": org,
        "currency": "USD",
        "at": "2026-12-12T10:00:00.000Z",
        "period": period,
        "from": "2026-12-05T10:00:00.000Z",
        "to": "2026-12-12T10:00:00.000Z",
        "bucket": "day",
        "time_zone": "UTC",
        "recorded_since": "2026-12-12T00:00:00.000Z",
        "egress_through": "2026-12-12T05:00:00.000Z",
        "by_type": {"computed": [], "real": []},
        "models": [],
        "series": {"buckets": [], "computed": {name: [] for name in TYPES}, "real": {"tokens": [], "runtime": []}},
    }


def overview_answer(org: str, people: list[str], task: str) -> dict[str, Any]:
    return {
        **head(org),
        "totals": {
            **totals(1_200_000, 2_345_678),
            "tasks": 1,
            "people": len(people),
            "without_task": {"real_micro_usd": 5, "charges": 1},
        },
        "by_person": [
            {
                "user_id": user,
                "real_micro_usd": 1_200_000,
                "computed_micro_usd": 2_345_678,
                "real_share": 1,
                "computed_share": 1,
                "tasks": 1,
                "computed": dict.fromkeys(TYPES, 0),
                "real": {"tokens": 0, "runtime": 0},
            }
            for user in people
        ],
        "people_more": 0,
        "top_tasks": [
            {
                "task_id": task,
                "number": 7,
                "wg_id": uuid7(),
                "readable": False,
                "responsible_id": people[0],
                "real_micro_usd": 1_200_000,
                "computed_micro_usd": 2_345_678,
            }
        ],
        "tasks_more": 0,
        "rates": {"market_prices": [], "token_bases": ["provider"], "price_list_versions": [1]},
    }


def person_answer(org: str, user: str, tasks: list[str], following: str | None) -> dict[str, Any]:
    return {
        **head(org),
        "user_id": user,
        "totals": totals(10, 20),
        "tasks": [
            {
                "task_id": task,
                "number": n,
                "wg_id": uuid7(),
                "readable": True,
                "state": "idle",
                "status": "open",
                "real_micro_usd": 10,
                "computed_micro_usd": 20,
            }
            for n, task in enumerate(tasks, 1)
        ],
        "next": following,
    }


class Served:
    """A cost route of the hub double: the answers in order (the last one again), and the queries it got."""

    def __init__(self, hub: HubFake, path: str, *answers: tuple[int, Json]) -> None:
        self.answers = list(answers)
        self.queries: list[dict[str, str]] = []
        hub.hooks[("GET", path)] = self

    def __call__(self, body: Any, request: Request) -> tuple[int, Json]:
        self.queries.append(dict(request.query))
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


@pytest.fixture
def on(hub: HubFake) -> HubFake:
    hub.features = dict(ON)
    return hub


def paths(hub: HubFake, start: int) -> list[str]:
    return [request.path for request in hub.requests[start:]]


# --- costs overview ---


def test_overview_prints_the_hub_answer_with_labels_names_and_headline(
    tool: Tool, on: HubFake, account: User, tmp_path: Path
) -> None:
    _bob_tool, bob, org, _wg = reader(tool, on, tmp_path)
    stranger, task = uuid7(), uuid7()
    answer = overview_answer(org, [bob.id, stranger], task)
    route = Served(on, f"/v1/orgs/{org}/costs", (200, copy.deepcopy(answer)))
    seen = len(on.requests)
    code, shown = tool.run("costs", "overview", "--org", org, "--period", "7d")
    assert code == 0, shown
    # the feature is asked first, then the cost route once
    asked = paths(on, seen)
    assert asked.count(f"/v1/orgs/{org}/costs") == 1
    assert "/v1/config" in asked[: asked.index(f"/v1/orgs/{org}/costs")]
    assert route.queries == [{"period": "7d"}]
    assert shown["labels"] == LABELS
    assert shown["headline"] == {
        "real": "Real costs (charged): USD 1.20",
        "computed": "Computed costs (equivalent at market prices): USD 2.345678",
    }
    # the hub's figures unchanged, people named from the member list, an unknown person unnamed
    assert shown["totals"] == answer["totals"]
    assert [row["name"] for row in shown["by_person"]] == ["Bob", None]
    assert [{k: v for k, v in row.items() if k != "name"} for row in shown["by_person"]] == answer["by_person"]
    assert shown["top_tasks"] == [{**answer["top_tasks"][0], "responsible": "Bob"}]
    rest = {k: v for k, v in shown.items() if k not in ("ok", "labels", "headline", "by_person", "top_tasks")}
    assert rest == {k: v for k, v in answer.items() if k not in ("by_person", "top_tasks")}


def test_overview_passes_every_period_option_and_the_full_lists(tool: Tool, on: HubFake, account: User) -> None:
    org = private_org(on, account)
    route = Served(on, f"/v1/orgs/{org}/costs", (200, overview_answer(org, [account.id], uuid7())))
    code, shown = tool.run(
        "costs",
        "overview",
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
        "--people-sort",
        "tasks_asc",
        "--tasks-sort",
        "number_desc",
        "--models-sort",
        "tokens_asc",
    )
    assert code == 0, shown
    # the instants in the hub's form (UTC, milliseconds, a finer fraction cut), the orders as given
    assert route.queries == [
        {
            "period": "range",
            "from": "2026-12-01T00:00:00.000Z",
            "to": "2026-12-08T00:30:00.123Z",
            "bucket": "hour",
            "tz": "Europe/Zurich",
            "people": "all",
            "tasks": "all",
            "people_sort": "tasks_asc",
            "tasks_sort": "number_desc",
            "models_sort": "tokens_asc",
        }
    ]
    SCHEMAS.validate("api/org-costs.request.json", route.queries[0])
    # without options the hub's defaults apply: no query at all
    assert tool.run("costs", "overview", "--org", org)[0] == 0
    assert route.queries[-1] == {}


def test_a_cut_list_of_models_is_named(tool: Tool, on: HubFake, account: User) -> None:
    """The hub's `models_truncated` reaches the reader of both commands unchanged; without it, nothing is added."""
    org, user = private_org(on, account), account.id
    answer = {**overview_answer(org, [user], uuid7()), "models_truncated": True}
    Served(on, f"/v1/orgs/{org}/costs", (200, answer))
    Served(
        on,
        f"/v1/orgs/{org}/costs/people/{user}",
        (200, {**person_answer(org, user, [uuid7()], None), "models_truncated": True}),
    )
    assert tool.run("costs", "overview", "--org", org)[1]["models_truncated"] is True
    assert tool.run("costs", "person", "--org", org, "--user", user)[1]["models_truncated"] is True
    Served(on, f"/v1/orgs/{org}/costs", (200, overview_answer(org, [user], uuid7())))
    assert "models_truncated" not in tool.run("costs", "overview", "--org", org)[1]


def test_overview_of_an_empty_period(tool: Tool, on: HubFake, account: User) -> None:
    org = private_org(on, account)
    empty = {
        **head(org, "today"),
        "totals": {**totals(0, 0), "tasks": 0, "people": 0},
        "by_person": [],
        "people_more": 0,
        "top_tasks": [],
        "tasks_more": 0,
    }
    Served(on, f"/v1/orgs/{org}/costs", (200, empty))
    code, shown = tool.run("costs", "overview", "--org", org, "--period", "today")
    assert code == 0, shown
    assert (shown["by_person"], shown["top_tasks"]) == ([], [])
    assert shown["headline"] == {
        "real": "Real costs (charged): USD 0.00",
        "computed": "Computed costs (equivalent at market prices): USD 0.00",
    }


def test_member_names_that_cannot_be_read_name_nobody(
    tool: Tool, on: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    org = private_org(on, account)
    Served(on, f"/v1/orgs/{org}/costs", (200, overview_answer(org, [account.id], uuid7())))

    def refused(self: Account, org: str) -> Any:
        raise PlatformError("hub_refused")

    monkeypatch.setattr(Account, "names", refused)
    shown = tool.run("costs", "overview", "--org", org)[1]
    assert (shown["by_person"][0]["name"], shown["top_tasks"][0]["responsible"]) == (None, None)


# --- costs person ---


def test_person_pages_with_the_hub_cursor(tool: Tool, on: HubFake, account: User, tmp_path: Path) -> None:
    _bob_tool, bob, org, _wg = reader(tool, on, tmp_path)
    first, second = [uuid7(), uuid7()], [uuid7()]
    page1 = person_answer(org, bob.id, first, "c-50")
    page2 = person_answer(org, bob.id, second, None)
    route = Served(on, f"/v1/orgs/{org}/costs/people/{bob.id}", (200, page1), (200, page2))
    code, shown = tool.run("costs", "person", "--org", org, "--user", bob.id, "--period", "30d", "--tz", "UTC")
    assert code == 0, shown
    assert shown["next_before"] == "c-50"
    assert "next" not in shown
    assert (shown["name"], shown["labels"]) == ("Bob", LABELS)
    assert shown["headline"]["real"] == "Real costs (charged): USD 0.00001"
    assert shown["tasks"] == page1["tasks"]
    assert shown["totals"] == page1["totals"]
    code, last = tool.run(
        "costs", "person", "--org", org, "--user", bob.id, "--period", "30d", "--before", "c-50", "--sort", "real_asc"
    )
    assert code == 0, last
    assert ([row["task_id"] for row in last["tasks"]], last["next_before"]) == (second, None)
    assert route.queries == [{"period": "30d", "tz": "UTC"}, {"period": "30d", "sort": "real_asc", "before": "c-50"}]
    tool.run("costs", "person", "--org", org, "--user", bob.id, "--models-sort", "real_desc")
    assert route.queries[-1] == {"models_sort": "real_desc"}


def test_person_without_costs_answers_zeros_and_an_empty_cursor_ends(tool: Tool, on: HubFake, account: User) -> None:
    org, user = private_org(on, account), uuid7()
    Served(
        on, f"/v1/orgs/{org}/costs/people/{user}", (200, {**person_answer(org, user, [], ""), "totals": totals(0, 0)})
    )
    code, shown = tool.run("costs", "person", "--org", org, "--user", user)
    assert code == 0, shown
    assert (shown["tasks"], shown["next_before"], shown["name"]) == ([], None, None)


# --- the shared contract ---


@pytest.mark.parametrize("fixture", ["basic", "empty-truncated", "member-without-market-prices"])
def test_overview_of_the_shared_fixtures_and_queries_of_the_contract(
    tool: Tool, on: HubFake, account: User, fixture: str
) -> None:
    """The hub's answers of `contracts/fixtures/api/org-costs.response/valid` pass unchanged (besides the tool's
    additions), and every query the tool sends matches `contracts/api/org-costs.request.json`. The answer of a member
    who is no admin has no `rates.market_prices` (they are an admin's): the tool adds none."""
    org = private_org(on, account)
    answer = {**json.loads((FIXTURES / "org-costs.response" / "valid" / f"{fixture}.json").read_text()), "org_id": org}
    route = Served(on, f"/v1/orgs/{org}/costs", (200, copy.deepcopy(answer)))
    for argv in (
        (),
        ("--period", "range", "--from", "2026-12-01T00:00:00.000Z", "--to", "2026-12-08T00:00:00.000Z"),
        ("--period", "7d", "--bucket", "hour", "--tz", "Europe/Zurich", "--all-people", "--all-tasks"),
        ("--all-people", "--people-sort", "real_asc", "--all-tasks", "--tasks-sort", "number_asc"),
        ("--models-sort", "real_desc"),
    ):
        code, shown = tool.run("costs", "overview", "--org", org, *argv)
        assert code == 0, shown
        added = ("ok", "labels", "headline", "by_person", "top_tasks")
        assert {k: v for k, v in shown.items() if k not in added} == {
            k: v for k, v in answer.items() if k not in ("by_person", "top_tasks")
        }
        assert [{k: v for k, v in row.items() if k != "name"} for row in shown["by_person"]] == answer["by_person"]
        assert [{k: v for k, v in r.items() if k != "responsible"} for r in shown["top_tasks"]] == answer["top_tasks"]
        assert ("market_prices" in shown["rates"]) is ("market_prices" in answer["rates"])
    for query in route.queries:
        SCHEMAS.validate("api/org-costs.request.json", query)


def test_person_of_the_shared_fixture_and_queries_of_the_contract(tool: Tool, on: HubFake, account: User) -> None:
    org = private_org(on, account)
    answer = {
        **json.loads((FIXTURES / "org-costs-person.response" / "valid" / "basic.json").read_text()),
        "org_id": org,
    }
    user = answer["user_id"]
    route = Served(on, f"/v1/orgs/{org}/costs/people/{user}", (200, copy.deepcopy(answer)))
    for argv in (
        (),
        ("--period", "30d", "--tz", "UTC", "--before", "c-50", "--sort", "number_desc"),
        ("--models-sort", "tokens_asc"),
    ):
        code, shown = tool.run("costs", "person", "--org", org, "--user", user, *argv)
        assert code == 0, shown
        added = ("ok", "labels", "headline", "name", "next_before")
        assert {k: v for k, v in shown.items() if k not in added} == {k: v for k, v in answer.items() if k != "next"}
        assert shown["next_before"] is None
    for query in route.queries:
        SCHEMAS.validate("api/org-costs-person.request.json", query)


def test_the_guide_examples_reach_the_hub_in_its_form(tool: Tool, on: HubFake, account: User) -> None:
    """Every `costs` example of the guide runs, and what it sends is a query of the contract - the hub's time form
    with milliseconds although the guide writes `2026-12-01T00:00:00Z` (review 2, defect 1)."""
    org = private_org(on, account)
    user = account.id
    overview = Served(on, f"/v1/orgs/{org}/costs", (200, overview_answer(org, [user], uuid7())))
    person = Served(on, f"/v1/orgs/{org}/costs/people/{user}", (200, person_answer(org, user, [uuid7()], None)))
    guide = (Path(costs.__file__).with_name("guide.md")).read_text(encoding="utf-8")
    ours = ("agent-platform costs overview ", "agent-platform costs person ")  # `costs value`: test_aivalue.py
    examples = [line.split("#")[0].split() for line in guide.splitlines() if line.startswith(ours)]
    assert len(examples) >= 4
    assert any("2026-12-01T00:00:00Z" in words for words in examples)
    for words in examples:
        argv = [{"<org_id>": org, "<user_id>": user, "<next_before>": "c-50"}.get(word, word) for word in words[1:]]
        code, shown = tool.run(*argv)
        assert code == 0, (argv, shown)
    assert overview.queries
    assert person.queries
    window = {"from": "2026-12-01T00:00:00.000Z", "to": "2026-12-08T00:00:00.000Z"}
    assert window.items() <= overview.queries[1].items()
    for query in overview.queries:
        SCHEMAS.validate("api/org-costs.request.json", query)
    for query in person.queries:
        SCHEMAS.validate("api/org-costs-person.request.json", query)


def test_an_instant_in_the_hub_form() -> None:
    assert costs.instant(None) is None
    assert costs.instant("2026-12-01T00:00:00Z") == "2026-12-01T00:00:00.000Z"
    assert costs.instant("2026-12-01T00:59:59.9999-02:30") == "2026-12-01T03:29:59.999Z"
    # the edge of the calendar has no UTC time: refused, never an exception of the tool
    for text in ("2026-12-01T00:00:00", "2026-12-01", "now", "0001-01-01T00:00:00+05:00", "9999-12-31T23:59:59-05:00"):
        with pytest.raises(PlatformError) as refused:
            costs.instant(text)
        assert refused.value.code == "invalid_argument"


# --- the switch, refusals and malformed answers ---


@pytest.mark.parametrize(
    "features",
    [{"cost_monitoring": False}, None, {"work_management": True}, {"cost_monitoring": "true"}, ["cost_monitoring"]],
    ids=["off", "older-hub", "no-switch", "text", "no-object"],
)
def test_off_ends_with_cost_monitoring_off_before_any_cost_request(
    tool: Tool, hub: HubFake, account: User, features: Any
) -> None:
    org = private_org(hub, account)
    if isinstance(features, list):
        hub.override("r_config", lambda request, body: (200, {"features": features}))
    else:
        hub.features = features
    seen = len(hub.requests)
    for argv in (("overview", "--org", org), ("person", "--org", org, "--user", account.id)):
        code, shown = tool.run("costs", *argv)
        assert code != 0
        assert shown == {
            "ok": False,
            "error": "hub_refused",
            "reason": "cost_monitoring_off",
            "next": NEXT_FOR_REASON[("hub_refused", "cost_monitoring_off")],
        }
    # its own sentence, not the general step of the code, and it names commands that read costs without the feature
    assert str(shown["next"]).startswith("Cost monitoring is switched off on this hub")
    assert shown["next"] != NEXT["hub_refused"]
    assert "`agent-platform billing --org <org_id>`" in str(shown["next"])
    # the switch was asked once per run, and no request reached a cost route
    asked = paths(hub, seen)
    assert asked.count("/v1/config") == 2
    assert [path for path in asked if "/costs" in path] == []


def test_a_hub_that_cannot_be_asked_is_not_switched_off(tool: Tool, hub: HubFake, account: User) -> None:
    hub.override("r_config", lambda request, body: (503, {"error": "unavailable"}))
    shown = tool.run("costs", "overview", "--org", private_org(hub, account))[1]
    assert (shown["error"], shown.get("hub_error"), shown.get("reason")) == ("hub_refused", "unavailable", None)


def test_refusals_of_the_hub(tool: Tool, on: HubFake, account: User) -> None:
    org = private_org(on, account)
    # no member of the organization, or an unknown one: not_found alike (the double has no route without a hook)
    assert tool.run("costs", "overview", "--org", uuid7())[1]["hub_error"] == "not_found"
    assert tool.run("costs", "person", "--org", uuid7(), "--user", account.id)[1]["hub_error"] == "not_found"
    invalid = (400, {"error": "request_invalid", "detail": {"pointers": ["/to"]}})
    Served(on, f"/v1/orgs/{org}/costs", invalid)
    shown = tool.run("costs", "overview", "--org", org, "--period", "range", "--to", "2027-01-01T00:00:00Z")[1]
    assert (shown["ok"], shown.get("hub_error")) == (False, "request_invalid"), shown
    Served(on, f"/v1/orgs/{org}/costs/people/{account.id}", (403, {"error": "forbidden"}))
    shown = tool.run("costs", "person", "--org", org, "--user", account.id)[1]
    assert (shown["ok"], shown.get("hub_error")) == (False, "forbidden"), shown


@pytest.mark.parametrize(
    "argv",
    [
        ("overview", "--org", "x"),
        ("overview", "--org", "{org}", "--period", "week"),
        ("overview", "--org", "{org}", "--bucket", "minute"),
        ("overview",),
        ("person", "--org", "{org}"),
        ("person", "--org", "{org}", "--user", "x"),
        ("overview", "--org", "{org}", "--period", "range", "--from", "2026-12-01T00:00:00"),  # no zone
        ("overview", "--org", "{org}", "--period", "range", "--from", "2026-12-01"),
        ("overview", "--org", "{org}", "--period", "range", "--from", "yesterday"),
        ("overview", "--org", "{org}", "--period", "range", "--from", "2026-12-01T00:00:00Z", "--to", "soon"),
        ("overview", "--org", "{org}", "--people-sort", "number_asc"),
        ("overview", "--org", "{org}", "--tasks-sort", "tasks_desc"),
        ("overview", "--org", "{org}", "--models-sort", "number_desc"),
        ("person", "--org", "{org}", "--user", "{org}", "--models-sort", "number_desc"),
        ("overview", "--org", "{org}", "--period", "range", "--from", "0001-01-01T00:00:00+05:00"),
        ("person", "--org", "{org}", "--user", "{org}", "--sort", "name_asc"),
    ],
)
def test_invalid_arguments(tool: Tool, on: HubFake, account: User, argv: tuple[str, ...]) -> None:
    org = private_org(on, account)
    shown = tool.run("costs", *(word.replace("{org}", org) for word in argv))[1]
    assert shown["error"] == "invalid_argument", shown


def test_overview_answers_of_another_form_are_invalid(tool: Tool, on: HubFake, account: User) -> None:
    org = private_org(on, account)
    good = overview_answer(org, [account.id], uuid7())
    broken = [
        {**good, "org_id": uuid7()},
        {**good, "totals": None},
        {**good, "totals": {**good["totals"], "real_micro_usd": "1"}},
        {**good, "totals": {**good["totals"], "computed_micro_usd": True}},
        {**good, "by_person": None},
        {**good, "top_tasks": ["x"]},
    ]
    for answer in broken:
        Served(on, f"/v1/orgs/{org}/costs", (200, answer))
        assert tool.run("costs", "overview", "--org", org)[1].get("reason") == "response_invalid", answer


def test_person_answers_of_another_form_are_invalid(tool: Tool, on: HubFake, account: User) -> None:
    org, user = private_org(on, account), uuid7()
    good = person_answer(org, user, [uuid7()], None)
    broken = [
        {**good, "org_id": uuid7()},
        {**good, "user_id": uuid7()},
        {**good, "next": 5},
        {**good, "tasks": "x"},
        {**good, "totals": {}},
    ]
    for answer in broken:
        Served(on, f"/v1/orgs/{org}/costs/people/{user}", (200, answer))
        assert tool.run("costs", "person", "--org", org, "--user", user)[1].get("reason") == "response_invalid", answer


# --- units ---


def test_usd_is_display_only_and_exact() -> None:
    assert [costs.usd(n) for n in (0, 5, 1_200_000, 1_234_567, 12_000_000_000, 1.5)] == [
        "USD 0.00",
        "USD 0.000005",
        "USD 1.20",
        "USD 1.234567",
        "USD 12000.00",
        "USD 0.0000015",
    ]
    assert [costs.usd(n) for n in (None, "1", True, float("inf"))] == [None] * 4


def test_the_refusal_names_no_detail_of_the_hub() -> None:
    refusal = costs.switched_off()
    assert (refusal.code, refusal.fields, refusal.detail) == ("hub_refused", {"reason": "cost_monitoring_off"}, {})
