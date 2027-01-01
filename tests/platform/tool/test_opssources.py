"""U-TOOL-opssources: `agent-platform platform source add|list|retire` (ADR-4755).

The tool prints the report token only from the hub's one answer, refuses a malformed name, origin or ID before the hub
is asked, shows a result past its `stale_at` grey, and passes the hub's refusals on."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from agent_runner.crypto.encoding import format_time
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .hubfake import HubFake, User

PATH = "/v1/platform/ops-sources"
ORIGIN = "https://hub-a.example"
SOURCE = {"id": "01930028-0000-7000-8000-000000000081", "kind": "hub_env", "name": "hub-env-a", "origin": ORIGIN}
TOKEN = "A" * 43


def test_add_prints_the_token_of_the_one_answer(tool: Tool, hub: HubFake, account: User) -> None:
    seen: list[Any] = []

    def created(body: Any, request: Any) -> tuple[int, dict[str, Any]]:
        seen.append(body)
        return 200, {**SOURCE, **body, "origin": body.get("origin"), "token": TOKEN, "extra": "not printed"}

    hub.hooks[("POST", PATH)] = created
    code, shown = tool.run("platform", "source", "add", "--kind", "hub_env", "--name", "hub-env-a", "--origin", ORIGIN)
    assert code == 0, shown
    shown.pop("ok", None)
    assert shown == {**SOURCE, "token": TOKEN}
    code, shown = tool.run("platform", "source", "add", "--kind", "live_tests", "--name", "live-a")
    assert (code, shown["origin"], shown["token"]) == (0, None, TOKEN)
    environment = ("--kind", "hub_env", "--name", "hub-env-a", "--origin", ORIGIN)
    assert tool.run("platform", "source", "add", *environment, "--no-log-store")[0] == 0
    tests = ("--kind", "live_tests", "--name", "live-a")
    assert tool.run("platform", "source", "add", *tests, "--interval-seconds", "300")[0] == 0
    assert seen == [
        {"kind": "hub_env", "name": "hub-env-a", "origin": ORIGIN},
        {"kind": "live_tests", "name": "live-a"},
        {"kind": "hub_env", "name": "hub-env-a", "origin": ORIGIN, "log_store": False},
        {"kind": "live_tests", "name": "live-a", "interval_seconds": 300},
    ]
    # nothing out of form reaches the hub
    for field, args in (
        ("name", ("--kind", "live_tests", "--name", "Live A")),
        ("origin", ("--kind", "live_tests", "--name", "live-a", "--origin", ORIGIN)),
        ("origin", ("--kind", "hub_env", "--name", "hub-env-a")),
        ("origin", ("--kind", "hub_env", "--name", "hub-env-a", "--origin", "http://hub-a.example")),
        ("no-log-store", (*tests, "--no-log-store")),
        ("interval-seconds", (*environment, "--interval-seconds", "300")),
        ("interval-seconds", (*tests, "--interval-seconds", "59")),
        ("interval-seconds", (*tests, "--interval-seconds", "86401")),
    ):
        refused = tool.run("platform", "source", "add", *args)[1]
        assert (refused["error"], refused["field"]) == ("invalid_argument", field)
    assert len(seen) == 4
    hub.hooks[("POST", PATH)] = lambda body, request: (200, SOURCE)
    again = ("platform", "source", "add", "--kind", "live_tests", "--name", "live-a")
    assert tool.run(*again)[1]["reason"] == "response_invalid"
    hub.hooks[("POST", PATH)] = lambda body, request: (403, {"error": "forbidden"})
    assert tool.run(*again)[1]["hub_error"] == "forbidden"


def test_list_shows_an_old_result_grey(tool: Tool, hub: HubFake, account: User) -> None:
    now = datetime.now(UTC)
    fresh = {"kind": "hub", "state": "ok", "colour": "green", "stale_at": format_time(now + timedelta(hours=1))}
    old = {"kind": "tunnel", "state": "ok", "colour": "green", "stale_at": format_time(now - timedelta(hours=1))}
    none = {"kind": "host", "state": "not_reported", "colour": "grey", "stale_at": None}
    answer: dict[str, Any] = {"sources": [{**SOURCE, "items": [fresh, old, none]}], "truncated": False}
    hub.hooks[("GET", PATH)] = lambda body, request: (200, answer)
    code, shown = tool.run("platform", "source", "list")
    assert code == 0, shown
    assert shown["truncated"] is False
    assert shown["sources"][0]["items"] == [fresh, {**old, "state": "outdated", "colour": "grey"}, none]
    wrong: list[dict[str, Any]] = [{"sources": {}, "truncated": False}, {"sources": []}]
    for malformed in wrong:
        answer = malformed  # the hook above answers what the name holds now
        assert tool.run("platform", "source", "list")[1]["reason"] == "response_invalid"


def test_retire_ends_a_source(tool: Tool, hub: HubFake, account: User) -> None:
    source = uuid7()
    hub.hooks[("POST", f"{PATH}/{source}/retire")] = lambda body, request: (200, {"id": source, "retired": True})
    code, shown = tool.run("platform", "source", "retire", source)
    assert (code, shown["id"], shown["retired"]) == (0, source, True)
    assert tool.run("platform", "source", "retire", "not-an-id")[1]["error"] == "invalid_argument"
