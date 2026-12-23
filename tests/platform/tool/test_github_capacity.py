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
