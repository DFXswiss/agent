"""`session cache` and `subscriptions cache` (contract change CACHE-LIFETIME): the hub's prompt cache measurement as it
is, the span the tool asks an organization's for, every refusal and every answer of another form, against the hub
double of `fakes/cacheusage.py` and the shared contract fixtures."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from agent_platform import cacheusage, lookup
from agent_platform.cli import build_parser
from agent_runner.crypto.ids import uuid7
from tests.platform.contracts.harness import CONTRACTS

from .conftest import Tool
from .fakes.cacheusage import cache_usage
from .hubfake import HubFake, User
from .seeding import private_org

NOW = datetime(2026, 12, 18, 12, 7, 30, tzinfo=UTC)
FIXTURES = CONTRACTS / "fixtures" / "api"


def rows_of(name: str) -> list[dict[str, Any]]:
    """The rows of an answer of the real hub, as the shared contract fixture holds it."""
    found = json.loads((FIXTURES / f"{name}.response" / "valid" / "basic.json").read_text(encoding="utf-8"))
    return list(found["rows"])


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cacheusage, "now", lambda: NOW)


def queries(hub: HubFake, org: str) -> list[dict[str, str]]:
    path = f"/v1/orgs/{org}/usage/cache"
    return [dict(r.query) for r in hub.requests if (r.method, r.path) == ("GET", path)]


def served(hub: HubFake, path: str, answer: Any) -> None:
    def hook(body: Any, request: Any) -> tuple[int, Any]:
        return 200, answer

    hub.hooks[("GET", path)] = hook


# ------------------------------------------------------------------------------------------------------ a session


def test_the_measurement_of_a_session_as_the_hub_keeps_it(tool: Tool, hub: HubFake, account: User) -> None:
    session, rows = uuid7(), rows_of("session-cache")
    cache_usage(hub).sessions[session] = rows
    assert tool.run("session", "cache", "--session", session) == (0, {"ok": True, "session_id": session, "rows": rows})
    # a session without a measurement has no row
    other = uuid7()
    assert tool.run("session", "cache", "--session", other) == (0, {"ok": True, "session_id": other, "rows": []})


def test_a_session_the_hub_refuses_and_an_id_out_of_form(tool: Tool, hub: HubFake, account: User) -> None:
    session = uuid7()
    cache_usage(hub).hidden.add(session)
    code, refused = tool.run("session", "cache", "--session", session)
    assert code != 0
    assert (refused["error"], refused["hub_error"]) == ("hub_refused", "not_found")
    code, refused = tool.run("session", "cache", "--session", "not-an-id")
    assert code != 0
    assert refused["error"] == "invalid_argument"
    assert [r.path for r in hub.requests if r.path.endswith("/cache")] == [f"/v1/sessions/{session}/cache"]


# ------------------------------------------------------------------------------------------------ an organization


def test_the_measurement_of_a_workspace_over_the_last_seven_days(tool: Tool, hub: HubFake, account: User) -> None:
    org, rows = private_org(hub, account), rows_of("org-usage-cache")
    cache_usage(hub).orgs[org] = rows
    code, shown = tool.run("subscriptions", "cache", "--org", org)
    assert code == 0, shown
    span = {"since": "2026-12-11T12:07:30.000Z", "until": "2026-12-18T12:07:30.000Z"}
    assert queries(hub, org) == [span]
    assert shown == {"ok": True, "org_id": org, **span, "complete": True, "rows": rows}


@pytest.mark.parametrize(
    ("options", "query"),
    [
        # a start alone: the hub ends the span at its own now
        (["--since", "2026-12-17T13:00:00+01:00"], {"since": "2026-12-17T12:00:00.000Z"}),
        # an end alone: the seven days before it
        (
            ["--until", "2026-12-10T00:00:00Z"],
            {"since": "2026-12-03T00:00:00.000Z", "until": "2026-12-10T00:00:00.000Z"},
        ),
        (
            ["--since", "2026-12-09T00:00:00Z", "--until", "2026-12-10T00:00:00Z"],
            {"since": "2026-12-09T00:00:00.000Z", "until": "2026-12-10T00:00:00.000Z"},
        ),
        # a span at the last day there is: no time behind its end is computed
        (
            ["--since", "9999-12-30T00:00:00Z", "--until", "9999-12-31T00:00:00Z"],
            {"since": "9999-12-30T00:00:00.000Z", "until": "9999-12-31T00:00:00.000Z"},
        ),
    ],
)
def test_the_span_asked_for(tool: Tool, hub: HubFake, account: User, options: list[str], query: dict[str, str]) -> None:
    org = private_org(hub, account)
    code, shown = tool.run("subscriptions", "cache", "--org", org, *options)
    assert code == 0, shown
    assert queries(hub, org) == [query]
    assert (shown["since"], shown["rows"]) == (query["since"], [])


def test_a_span_out_of_form_is_refused_before_any_request(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    refused = {
        "time_invalid": ["--since", "yesterday"],
        "period_invalid": ["--since", "2026-12-10T00:00:00Z", "--until", "2026-12-09T00:00:00Z"],
    }
    for reason, options in refused.items():
        code, shown = tool.run("subscriptions", "cache", "--org", org, *options)
        assert (code != 0, shown["reason"]) == (True, reason)
    # more than seven days, and an end that is the start
    long = ["--since", "2026-12-01T00:00:00Z", "--until", "2026-12-08T00:00:00.001Z"]
    assert tool.run("subscriptions", "cache", "--org", org, *long)[1]["reason"] == "period_invalid"
    same = ["--since", "2026-12-01T00:00:00Z", "--until", "2026-12-01T00:00:00Z"]
    assert tool.run("subscriptions", "cache", "--org", org, *same)[1]["reason"] == "period_invalid"
    # an end whose seven days before it lie before the first time there is
    code, shown = tool.run("subscriptions", "cache", "--org", org, "--until", "0001-01-01T00:00:00Z")
    assert (code != 0, shown["error"], shown["reason"]) == (True, "invalid_argument", "period_invalid")
    assert tool.run("subscriptions", "cache", "--org", "not-an-id")[1]["error"] == "invalid_argument"
    assert queries(hub, org) == []


def test_an_organization_the_hub_refuses(tool: Tool, hub: HubFake, account: User) -> None:
    code, refused = tool.run("subscriptions", "cache", "--org", uuid7())
    assert code != 0
    assert (refused["error"], refused["hub_error"]) == ("hub_refused", "not_found")


# ------------------------------------------------------------------------------------------------ the answer's form

ROW = {
    "gap": "lt5m",
    "subscription_changed": False,
    "cache_ttl": "5m",
    "requests": 1,
    "cache_read_tokens": 2,
    "cache_write_tokens": 3,
    "cache_write_5m_tokens": 3,
    "cache_write_1h_tokens": 0,
}
BROKEN: list[dict[str, Any]] = [
    {**ROW, "gap": "soon"},
    {**ROW, "cache_ttl": "2h"},
    {**ROW, "subscription_changed": "no"},
    {**ROW, "subscription_changed": 0},
    {key: value for key, value in ROW.items() if key != "subscription_changed"},
    {**ROW, "requests": -1},
    {**ROW, "requests": True},
    {**ROW, "cache_write_1h_tokens": "0"},
    {key: value for key, value in ROW.items() if key != "cache_read_tokens"},
]


@pytest.mark.parametrize("rows", [None, {}, ["row"], *([row] for row in BROKEN)])
def test_a_session_answer_of_another_form_is_response_invalid(
    tool: Tool, hub: HubFake, account: User, rows: Any
) -> None:
    session = uuid7()
    served(hub, f"/v1/sessions/{session}/cache", {"session_id": session, "rows": rows})
    assert tool.run("session", "cache", "--session", session)[1]["reason"] == "response_invalid"


def test_an_answer_of_another_session_is_response_invalid(tool: Tool, hub: HubFake, account: User) -> None:
    session = uuid7()
    served(hub, f"/v1/sessions/{session}/cache", {"session_id": uuid7(), "rows": []})
    assert tool.run("session", "cache", "--session", session)[1]["reason"] == "response_invalid"
    served(hub, f"/v1/sessions/{session}/cache", {"session_id": session, "rows": [ROW]})
    assert tool.run("session", "cache", "--session", session)[1]["rows"] == [ROW]


@pytest.mark.parametrize(
    "change",
    [
        {"org_id": "0190f000-0000-7000-8000-0000000000a1"},
        {"since": None},
        {"until": 7},
        {"complete": "yes"},
        {"rows": None},
        {"rows": [ROW]},  # a row of an organization names its model
        {"rows": [{"model_id": 5, **ROW}]},
        *({"rows": [{"model_id": "m", **row}]} for row in BROKEN),
    ],
)
def test_an_organization_answer_of_another_form_is_response_invalid(
    tool: Tool, hub: HubFake, account: User, change: dict[str, Any]
) -> None:
    org = private_org(hub, account)
    head = {"org_id": org, "since": "2026-12-11T12:00:00.000Z", "until": "2026-12-18T12:07:30.000Z", "complete": True}
    served(hub, f"/v1/orgs/{org}/usage/cache", {**head, "rows": [], **change})
    assert tool.run("subscriptions", "cache", "--org", org)[1]["reason"] == "response_invalid"


def test_an_organization_answer_that_is_cut_says_so(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    head = {"org_id": org, "since": "2026-12-11T12:00:00.000Z", "until": "2026-12-18T12:07:30.000Z", "complete": False}
    rows = [{"model_id": None, **ROW}, {"model_id": "m", **ROW}]
    served(hub, f"/v1/orgs/{org}/usage/cache", {**head, "rows": rows})
    assert tool.run("subscriptions", "cache", "--org", org) == (0, {"ok": True, **head, "rows": rows})


# ------------------------------------------------------------------------------------------------------- the help


@pytest.mark.parametrize("query", ["cache lebensdauer", "cache-schreiben abo-wechsel", "prompt cache lifetime gap"])
def test_the_search_finds_both(query: str) -> None:
    found = [hit["command"] for hit in lookup.search(build_parser(), query)["results"]]
    assert "session cache" in found
    assert "subscriptions cache" in found


def test_the_commands_are_documented() -> None:
    root = Path(__file__).parents[3]
    guide = (root / "src" / "agent_platform" / "guide.md").read_text(encoding="utf-8")
    assert "agent-platform session cache --session <session_id>" in guide
    assert "agent-platform subscriptions cache --org <org_id>" in guide
    assert "`complete` false says that the span holds more rows than one answer" in guide
