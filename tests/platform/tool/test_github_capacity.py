"""U-TOOL-github-capacity: `agent-platform github capacity [--hours N]` (ADR-1914).

The tool reads the hub's capacity view of the GitHub credentials (`GET /v1/platform/github-capacity`) and prints it,
so a local agent and the hosted orchestrator have the same action (KONZEPT E-91). An hour count outside 1 to 168 never
reaches the hub, an answer without its budgets is refused, the hub's refusal is passed on. Red on the old state: there
was no such command."""

from __future__ import annotations

from typing import Any

from .conftest import Tool
from .hubfake import HubFake, User

PATH = "/v1/platform/github-capacity"
BUDGET = {"identity": "installation:31", "resource": "core", "limit": 6750, "summary": {}, "hours": []}


def test_capacity_prints_the_hub_s_view(tool: Tool, hub: HubFake, account: User) -> None:
    seen: list[dict[str, str]] = []

    def answered(body: Any, request: Any) -> tuple[int, dict[str, Any]]:
        seen.append(dict(request.query))
        return 200, {"hours": int(request.query.get("hours", "168")), "target_share": 0.6, "budgets": [BUDGET]}

    hub.hooks[("GET", PATH)] = answered
    code, shown = tool.run("github", "capacity")
    assert code == 0, shown
    assert (shown["hours"], shown["target_share"], shown["budgets"]) == (168, 0.6, [BUDGET])
    code, shown = tool.run("github", "capacity", "--hours", "24")
    assert (code, shown["hours"]) == (0, 24)
    assert seen == [{}, {"hours": "24"}]
    # an hour count the hub would refuse never reaches it
    assert tool.run("github", "capacity", "--hours", "169")[1]["error"] == "invalid_argument"
    assert tool.run("github", "capacity", "--hours", "0")[1]["error"] == "invalid_argument"
    assert len(seen) == 2
    hub.hooks[("GET", PATH)] = lambda body, request: (200, {"hours": 168, "budgets": {}})
    assert tool.run("github", "capacity")[1]["reason"] == "response_invalid"
    hub.hooks[("GET", PATH)] = lambda body, request: (403, {"error": "forbidden"})
    assert tool.run("github", "capacity")[1]["hub_error"] == "forbidden"


BREAKDOWN = "/v1/platform/github-capacity/breakdown"


def test_capacity_with_an_identity_prints_its_breakdown(tool: Tool, hub: HubFake, account: User) -> None:
    """The owner's addition (ADR-1914 addendum): one credential by endpoint, caller and task per hour."""
    seen: list[dict[str, str]] = []

    def answered(body: Any, request: Any) -> tuple[int, dict[str, Any]]:
        seen.append(dict(request.query))
        found = {"identity": request.query["identity"], "resource": "core", "hours": 24, "top": 10}
        return 200, {**found, "total": {"untasked": 0}, "by_hour": []}

    hub.hooks[("GET", BREAKDOWN)] = answered
    code, shown = tool.run("github", "capacity", "--identity", "installation:31", "--hours", "6", "--top", "5")
    assert code == 0, shown
    assert (shown["identity"], shown["by_hour"]) == ("installation:31", [])
    assert seen == [{"identity": "installation:31", "hours": "6", "top": "5"}]
    for bad in (
        ["--identity", "Bob"],
        ["--identity", "installation:31", "--hours", "25"],
        ["--identity", "installation:31", "--top", "26"],
        ["--identity", "installation:31", "--resource", "Core"],
        ["--top", "5"],  # a breakdown's option without the identity
    ):
        assert tool.run("github", "capacity", *bad)[1]["error"] == "invalid_argument", bad
    assert len(seen) == 1
    hub.hooks[("GET", BREAKDOWN)] = lambda body, request: (200, {"by_hour": {}, "total": {}})
    assert tool.run("github", "capacity", "--identity", "app:9")[1]["reason"] == "response_invalid"


QUOTA = "/v1/platform/github-quota"
FREE = {
    "limit": 10_000,
    "remaining": 3810,
    "percent": 38.1,
    "usable": 2,
    "live": 3,
    "reset_at": "2026-12-27T11:00:00.000Z",
}


def test_quota_prints_what_is_left_over_the_period(tool: Tool, hub: HubFake, account: User) -> None:
    """The figures of the chart "GitHub quota" (the owner's order of 2026-12-27), for a local agent as well."""
    seen: list[dict[str, str]] = []

    def answered(body: Any, request: Any) -> tuple[int, dict[str, Any]]:
        seen.append(dict(request.query))
        return 200, {"range": request.query.get("range", "24h"), "times": [60], "lines": [{"values": [0]}], "held": 3}

    hub.hooks[("GET", QUOTA)] = answered
    code, shown = tool.run("github", "quota")
    assert code == 0, shown
    assert (shown["range"], shown["lines"], shown["held"]) == ("24h", [{"values": [0]}], 3)
    assert tool.run("github", "quota", "--range", "90d")[1]["range"] == "90d"
    assert seen == [{}, {"range": "90d"}]
    # a period the hub would refuse never reaches it
    assert tool.run("github", "quota", "--range", "2h")[1]["error"] == "invalid_argument"
    assert len(seen) == 2
    hub.hooks[("GET", QUOTA)] = lambda body, request: (200, {"times": [], "lines": {}})
    assert tool.run("github", "quota")[1]["reason"] == "response_invalid"
    hub.hooks[("GET", QUOTA)] = lambda body, request: (403, {"error": "forbidden"})
    assert tool.run("github", "quota")[1]["hub_error"] == "forbidden"


def test_quota_puts_the_pages_of_the_hub_together(tool: Tool, hub: HubFake, account: User) -> None:
    """Every page is of the window of the first, the lines are in the hub's order and its figures stay its own."""

    def page(identity: str, after: str | None, **other: Any) -> dict[str, Any]:
        line = {
            "identity": identity,
            "kind": identity.partition(":")[0],
            "app": None,
            "account": None,
            "values": [1, 2],
        }
        whole = {"to": "2026-12-27T11:00:00.000Z", "times": [60, 120], "held": 7, "scarcest": "key:b", "free": FREE}
        return {**whole, "lines": [line], "next_after": after, **other}

    pages = {None: page("account:7", "account:7"), "account:7": page("installation:31", "installation:31")}
    pages["installation:31"] = page("key:b", None)
    seen: list[dict[str, str]] = []

    def answer(body: Any, request: Any) -> tuple[int, dict[str, Any]]:
        seen.append(dict(request.query))
        return 200, pages[request.query.get("after")]

    hub.hooks[("GET", QUOTA)] = answer
    code, shown = tool.run("github", "quota", "--range", "1h")
    assert code == 0, shown
    assert [found["identity"] for found in shown["lines"]] == ["installation:31", "account:7", "key:b"]
    assert (shown["held"], shown["scarcest"], "next_after" in shown) == (7, "key:b", False)
    assert shown["free"] == FREE  # the headline of the page, for a local agent as well
    assert [query.get("to") for query in seen] == [None, shown["to"], shown["to"]]
    # an order the hub no longer keeps: the read begins again, once
    refusals = [(409, {"error": "conflict"})]

    def replaced(body: Any, request: Any) -> tuple[int, dict[str, Any]]:
        return refusals.pop() if request.query.get("after") == "installation:31" and refusals else answer(body, request)

    hub.hooks[("GET", QUOTA)] = replaced
    seen.clear()
    assert tool.run("github", "quota", "--range", "1h") == (0, shown)
    assert [query.get("after") for query in seen] == [None, "account:7", None, "account:7", "installation:31"]
    refusals += [(409, {"error": "conflict"})] * 2
    assert tool.run("github", "quota")[1]["hub_error"] == "conflict"
    assert refusals == []
    hub.hooks[("GET", QUOTA)] = answer
    # a page of another window, and one that names itself and so never ends
    for wrong in (page("key:b", None, times=[120, 180]), page("key:b", "account:7")):
        pages["account:7"] = wrong
        assert tool.run("github", "quota")[1]["reason"] == "response_invalid"
    # and one that leads back to a page before the last
    pages |= {"account:7": page("key:a", "key:a"), "key:a": page("key:b", "account:7")}
    seen.clear()
    assert tool.run("github", "quota")[1]["reason"] == "response_invalid"
    assert [query.get("after") for query in seen] == [None, "account:7", "key:a"]
