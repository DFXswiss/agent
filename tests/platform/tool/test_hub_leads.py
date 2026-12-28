"""`wg hub-leads` (owner order of 2026-12-28): whether the hub leads the pull requests of a workgroup, a setting of the
workgroup, off by default - shown, set on and off, every refusal of the hub, every answer of another form, and the
search in German and English, against the hub double of `fakes/hubleads.py`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_platform import hubleads, lookup
from agent_platform.cli import build_parser
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .hubfake import HubFake, User
from .seeding import default_wg, reader

SET_AT = "2026-12-28T10:00:00.000Z"


def path(wg: str) -> str:
    return f"/v1/workgroups/{wg}/hub-leads"


def bodies(hub: HubFake, method: str, wg: str) -> list[Any]:
    return [json.loads(r.raw) if r.raw else None for r in hub.requests if (r.method, r.path) == (method, path(wg))]


def served(hub: HubFake, method: str, wg: str, status: int, answer: Any) -> None:
    def hook(body: Any, request: Any) -> tuple[int, Any]:
        return status, answer

    hub.hooks[(method, path(wg))] = hook


def test_never_set_is_off(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    code, shown = tool.run("wg", "hub-leads", "--wg", wg)
    assert code == 0, shown
    assert shown == {"ok": True, "wg_id": wg, "enabled": False, "set_by": None, "set_at": None}
    assert bodies(hub, "GET", wg) == [None]
    assert bodies(hub, "PUT", wg) == []


def test_on_off_and_show(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    code, on = tool.run("wg", "hub-leads", "--wg", wg, "--on")
    assert code == 0, on
    assert (on["wg_id"], on["enabled"], on["set_by"]) == (wg, True, account.id)
    assert isinstance(on["set_at"], str)
    shown = tool.run("wg", "hub-leads", "--wg", wg)[1]
    assert shown == on
    off = tool.run("wg", "hub-leads", "--wg", wg, "--off")[1]
    assert (off["enabled"], off["set_by"]) == (False, account.id)
    assert tool.run("wg", "hub-leads", "--wg", wg)[1]["enabled"] is False
    # a change sends only the value, and reads nothing first
    assert bodies(hub, "PUT", wg) == [{"enabled": True}, {"enabled": False}]
    assert bodies(hub, "GET", wg) == [None, None]


def test_on_and_off_together_are_refused(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    assert tool.run("wg", "hub-leads", "--wg", wg, "--on", "--off")[0] != 0
    assert tool.run("wg", "hub-leads")[0] != 0
    assert bodies(hub, "PUT", wg) == []


@pytest.mark.parametrize(
    "wg", ["x", "", "01234567-89ab-4def-8123-456789abcdef", "0193F5A2-7C3B-7D4E-8F5A-6B7C8D9E0F1A"]
)
def test_an_invalid_id_is_refused_before_any_request(tool: Tool, hub: HubFake, account: User, wg: str) -> None:
    for extra in ((), ("--on",), ("--off",)):
        seen = len(hub.requests)
        code, refused = tool.run("wg", "hub-leads", "--wg", wg, *extra)
        assert code != 0
        assert (refused["error"], refused["reason"]) == ("invalid_argument", "wg"), extra
        assert [r.path for r in hub.requests[seen:] if r.path.endswith("/hub-leads")] == []
    with pytest.raises(PlatformError) as caught:
        hubleads.wg_hub_leads(None, wg, True)  # type: ignore[arg-type]
    assert caught.value.code == "invalid_argument"


def test_not_found(tool: Tool, hub: HubFake, account: User) -> None:
    unknown = uuid7()
    for extra in ((), ("--on",)):
        refused = tool.run("wg", "hub-leads", "--wg", unknown, *extra)[1]
        assert (refused["error"], refused["hub_error"]) == ("hub_refused", "not_found"), extra


def test_a_member_who_is_no_admin_reads_but_does_not_set(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path
) -> None:
    other, _bob, _team, wg = reader(tool, hub, tmp_path)
    shown = other.run("wg", "hub-leads", "--wg", wg)[1]
    assert (shown["ok"], shown["enabled"], shown["set_by"]) == (True, False, None)
    refused = other.run("wg", "hub-leads", "--wg", wg, "--on")[1]
    assert (refused["error"], refused["hub_error"]) == ("hub_refused", "forbidden")
    # the admin sets it, the member sees it
    assert tool.run("wg", "hub-leads", "--wg", wg, "--on")[1]["enabled"] is True
    assert other.run("wg", "hub-leads", "--wg", wg)[1]["enabled"] is True


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (403, "forbidden"),  # an archived workgroup
        (403, "mode_needs_instruction"),  # an agent that acts as a platform session
        (404, "not_found"),
    ],
)
def test_every_refusal_of_the_hub(tool: Tool, hub: HubFake, account: User, status: int, error: str) -> None:
    wg = default_wg(hub, account)
    for flag in ("--on", "--off"):
        served(hub, "PUT", wg, status, {"error": error})
        refused = tool.run("wg", "hub-leads", "--wg", wg, flag)[1]
        assert (refused["ok"], refused["error"], refused["hub_error"]) == (False, "hub_refused", error), flag
    served(hub, "GET", wg, status, {"error": error})
    refused = tool.run("wg", "hub-leads", "--wg", wg)[1]
    assert (refused["error"], refused["hub_error"]) == ("hub_refused", error)


def _answer(**changes: Any) -> dict[str, Any]:
    return {"enabled": True, "set_by": uuid7(), "set_at": SET_AT, **changes}


INVALID: list[Any] = [
    [],
    "on",
    {"enabled": True, "set_by": None},
    {**_answer(), "wg_id": uuid7()},
    _answer(enabled="yes"),
    _answer(enabled=1),
    _answer(enabled=None),
    _answer(set_by="x"),
    _answer(set_by=1),
    _answer(set_by="0193F5A2-7C3B-7D4E-8F5A-6B7C8D9E0F1A"),
    _answer(set_at="2026-12-28"),
    _answer(set_at="2026-12-28T10:00:00Z"),
    _answer(set_at=1),
    _answer(set_at=None),
    _answer(set_by=None),
]


@pytest.mark.parametrize("answer", INVALID, ids=[str(index) for index in range(len(INVALID))])
def test_an_answer_of_another_form_is_response_invalid(tool: Tool, hub: HubFake, account: User, answer: Any) -> None:
    wg = default_wg(hub, account)
    for method, extra in (("GET", ()), ("PUT", ("--on",)), ("PUT", ("--off",))):
        served(hub, method, wg, 200, answer)
        refused = tool.run("wg", "hub-leads", "--wg", wg, *extra)[1]
        assert (refused["ok"], refused["reason"]) == (False, "response_invalid"), (method, extra)


def test_a_valid_answer_is_passed_on_as_the_hub_gave_it(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    answer = _answer(enabled=False)
    served(hub, "GET", wg, 200, answer)
    assert tool.run("wg", "hub-leads", "--wg", wg)[1] == {"ok": True, "wg_id": wg, **answer}
    never = {"enabled": True, "set_by": None, "set_at": None}
    served(hub, "PUT", wg, 200, never)
    assert tool.run("wg", "hub-leads", "--wg", wg, "--on")[1] == {"ok": True, "wg_id": wg, **never}


def _found(query: str) -> list[str]:
    return [hit["command"] for hit in lookup.search(build_parser(), query)["results"]]


@pytest.mark.parametrize(
    "query",
    [
        "hub führt pull requests",
        "Koordinator Arbeitsgruppe",
        "hub leads pull requests",
        "coordinator workgroup",
    ],
)
def test_the_search_finds_it_first(query: str) -> None:
    assert _found(query)[0] == "wg hub-leads", query


@pytest.mark.parametrize("query", ["hub lead", "hub leitet pull requests", "koordinator", "coordinator setting"])
def test_the_search_finds_it(query: str) -> None:
    assert "wg hub-leads" in _found(query), query


def test_the_command_is_documented() -> None:
    commands = dict(lookup.walk(build_parser()))
    doc = commands["wg hub-leads"].doc
    assert doc is not None
    assert doc.example == "agent-platform wg hub-leads --wg <wg_id>"
    assert doc.then == "agent-platform pr list --wg <wg_id>"
    guide = (Path(__file__).parents[3] / "src" / "agent_platform" / "guide.md").read_text(encoding="utf-8")
    assert "agent-platform wg hub-leads --wg <wg_id>" in guide
    assert "It is a setting of each workgroup, off by default" in guide
    assert "Off: the hub switches no working mode on by itself" in guide
