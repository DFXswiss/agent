"""`subscriptions workspace-hours` against the hub double (WS-HOURS, ADR-896 section 8): the span the web reads for a
range for the organization given, the hub's answer as it is - every figure, every line and the sums of the further lines
the hub's -, the refusal of a hub that answers `404 not_found` (no member, or the feature off), and `response_invalid`
for a malformed answer."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from typing import Any

import pytest

from agent_platform import subhours
from tests.platform.contracts.harness import CONTRACTS

from .conftest import Tool
from .fakes.subscriptions import state_of
from .hubfake import HubFake, User

NOW = datetime(2026, 12, 2, 12, 7, 30, tzinfo=UTC)
ORG = "0190f000-0000-7000-8000-0000000000a1"
FIXTURES = CONTRACTS / "fixtures" / "api" / "org-usage-hours.response" / "valid"


def _fixture(name: str) -> dict[str, Any]:
    """An answer of the real hub, as the shared contract fixture holds it."""
    return dict(json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8")))


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subhours, "now_ms", lambda: int(NOW.timestamp() * 1000))


def test_the_hours_of_a_workspace_as_the_hub_sums_them(tool: Tool, hub: HubFake, account: User) -> None:
    state = state_of(hub)
    answer = _fixture("rest")
    state.workspace_hours = answer
    code, found = tool.run("subscriptions", "workspace-hours", "--org", ORG, "--minute", "0")
    assert code == 0
    assert state.workspace_queries[-1] == (
        ORG,
        {"since": "2026-12-01T12:00:00.000Z", "until": "2026-12-02T12:07:30.000Z", "minute": "0"},
    )
    assert found == {
        "ok": True,
        "org": ORG,
        "range": "24h",
        "since": answer["since"],
        "until": answer["until"],
        "minute": 0,
        "total": answer["total"],
        "hours": answer["hours"],
        "people": answer["people"],
        "categories": answer["categories"],
        "people_rest": answer["people_rest"],
        "categories_rest": answer["categories_rest"],
    }
    # another range at half past; a split without further lines has no rest
    state.workspace_hours = _fixture("basic")
    found = tool.run("subscriptions", "workspace-hours", "--org", ORG, "--range", "7d", "--minute", "30")[1]
    assert state.workspace_queries[-1][1]["since"] == "2026-11-25T11:30:00.000Z"
    assert (found["minute"], found["total"], found["people_rest"], found["categories_rest"]) == (30, 1600, None, None)
    assert "note" not in found
    # while the hub still sums hours of the span the answer says so (SUB-HOURS-PREPARED)
    state.workspace_hours = _fixture("not-prepared")
    assert tool.run("subscriptions", "workspace-hours", "--org", ORG)[1]["note"] == subhours.UNPREPARED
    assert tool.run("subscriptions", "workspace-hours", "--org", ORG, "--range", "1y")[1]["reason"] == "range"
    assert tool.run("subscriptions", "workspace-hours", "--org", ORG, "--minute", "7")[1]["reason"] == "minute"


def test_a_hub_that_refuses_the_workspace_is_an_error(tool: Tool, hub: HubFake, account: User) -> None:
    """Not a member, or the feature `workspace_usage` off: the hub's `404 not_found` reaches the caller."""
    state_of(hub).workspace_hours = None
    code, found = tool.run("subscriptions", "workspace-hours", "--org", ORG, "--minute", "0")
    assert code != 0
    assert found["ok"] is False
    assert "not_found" in json.dumps(found)
    code, found = tool.run("subscriptions", "workspace-hours", "--org", "not-an-id", "--minute", "0")
    assert code != 0
    assert found["ok"] is False


def _broken(path: tuple[str | int, ...], value: object) -> dict[str, Any]:
    answer = copy.deepcopy(_fixture("rest"))
    holder: Any = answer
    for key in path[:-1]:
        holder = holder[key]
    holder[path[-1]] = value
    return dict(answer)


@pytest.mark.parametrize(
    "answer",
    [
        {},
        _broken(("hours",), "noise"),
        _broken(("people",), None),
        _broken(("categories",), {}),
        _broken(("since",), "noon"),
        _broken(("total",), -1),
        _broken(("prepared",), "yes"),
        _broken(("hours", 0, "tokens"), True),
        _broken(("people", 0), "noise"),
        _broken(("people", 0, "user_id"), ""),
        _broken(("people", 0, "total"), 1.5),
        _broken(("people", 0, "tokens"), [1]),
        _broken(("people", 0, "tokens"), "noise"),
        _broken(("categories", 0, "category"), "workspace"),
        _broken(("people_rest",), "noise"),
        _broken(("people_rest", "count"), 1),
        _broken(("categories_rest", "total"), -1),
        _broken(("categories_rest", "tokens"), [1]),
    ],
)
def test_a_malformed_answer_is_refused(tool: Tool, hub: HubFake, account: User, answer: dict[str, object]) -> None:
    state_of(hub).workspace_hours = answer
    found = tool.run("subscriptions", "workspace-hours", "--org", ORG, "--minute", "0")[1]
    assert found["reason"] == "response_invalid"
