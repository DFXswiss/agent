"""`wg coordinator-figures`: the figures of the pull request process of named tasks, asked for and waited for, with and
without `--compare`, every refusal and every answer of another form, against the hub double of
`fakes/coordinatorfigures.py`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_platform import coordinatorfigures, lookup
from agent_platform.cli import build_parser
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.coordinatorfigures import ANSWER, figure
from .hubfake import HubFake, User
from .seeding import default_wg, reader

SINCE, UNTIL = "2026-12-01T00:00:00+01:00", "2026-12-08T00:00:00Z"
STATED = {"since": "2026-11-30T23:00:00.000Z", "until": "2026-12-08T00:00:00.000Z"}


@pytest.fixture(autouse=True)
def slept(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The waits of the tool, which pass at once."""
    waits: list[float] = []
    monkeypatch.setattr(coordinatorfigures, "SLEEP", waits.append)
    monkeypatch.setattr(coordinatorfigures, "CLOCK", lambda: sum(waits))
    return waits


def path(wg: str) -> str:
    return f"/v1/workgroups/{wg}/coordinator-figures"


def ask(tool: Tool, wg: str, *more: str, since: str = SINCE) -> tuple[int, dict[str, Any]]:
    return tool.run("wg", "coordinator-figures", "--wg", wg, "--since", since, *more)


def bodies(hub: HubFake, wg: str) -> list[Any]:
    return [json.loads(r.raw) for r in hub.requests if (r.method, r.path) == ("POST", path(wg))]


def served(hub: HubFake, wg: str, status: int, answer: Any) -> None:
    def hook(body: Any, request: Any) -> tuple[int, Any]:
        return status, answer

    hub.hooks[("POST", path(wg))] = hook


def test_the_figures_are_asked_for_and_waited_for(tool: Tool, hub: HubFake, account: User, slept: list[float]) -> None:
    wg, one, two = default_wg(hub, account), uuid7(), uuid7()
    code, shown = ask(tool, wg, "--task", one, "--task", two, "--until", UNTIL, "--json")
    assert code == 0, shown
    assert {key: shown[key] for key in ("wg_id", "state", *STATED)} == {"wg_id": wg, "state": "computed", **STATED}
    assert (shown["all"], shown["hub"], shown["items"]) == (ANSWER["all"], ANSWER["hub"], [])
    assert "compare" not in shown
    assert bodies(hub, wg) == [{"tasks": [one, two], **STATED}] * 2
    assert slept == [coordinatorfigures.POLL_S]


def test_compare_puts_the_mode_beside_no_mode(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    shown = ask(tool, wg, "--task", uuid7(), "--compare")[1]  # until now
    assert shown["compare"] == {
        "merge": {"mode": figure(1), "no_mode": None},
        "lost": {"mode": figure(None, "no_mode"), "no_mode": None},
    }


def test_a_figure_that_cannot_be_judged_is_shown_as_unknown(tool: Tool, hub: HubFake, account: User) -> None:
    """The hub computes the answer first. A merge nobody can judge leaves its figure without a number: the command names
    the reason and how many merges that are, for all tasks and on the side they are of, and never a 0."""
    wg = default_wg(hub, account)
    unknown = {**figure(None, "not_stored"), "left_out": 1}
    sides = {name: {"tasks": 1, "pulls": 1, "figures": {"skipped": unknown}} for name in ("all", "mode")}
    judged = {"tasks": 1, "pulls": 1, "figures": {"skipped": figure(0)}}
    figures = {**ANSWER, **sides, "no_mode": judged}
    asked = {"asked_at": STATED["until"], "computed_at": None, "figures": None}
    answers = [{"state": "computing", **asked}, {"state": "computed", **asked, "figures": figures}]
    hub.hooks[("POST", path(wg))] = lambda _body, _request: (200, answers.pop(0))
    code, shown = ask(tool, wg, "--task", uuid7(), "--until", UNTIL, "--compare")
    assert (code, answers) == (0, [])
    assert shown["all"]["figures"]["skipped"] == unknown
    assert (unknown["count"], unknown["not_measured"]) == (None, "not_stored")
    assert shown["compare"] == {"skipped": {"mode": unknown, "no_mode": figure(0)}}


@pytest.mark.parametrize("state", ["computing", "failed"])
def test_without_figures_the_state_is_shown(tool: Tool, hub: HubFake, account: User, state: str) -> None:
    wg = default_wg(hub, account)
    asked = {"state": state, "asked_at": STATED["until"], "computed_at": None, "figures": None}
    served(hub, wg, 200, asked)
    code, shown = ask(tool, wg, "--task", uuid7(), "--until", UNTIL)
    assert (code, shown) == (0, {"ok": True, "wg_id": wg, **STATED, "state": state})
    asks = coordinatorfigures.WAIT_S / coordinatorfigures.POLL_S + 1 if state == "computing" else 1
    assert len(bodies(hub, wg)) == asks


def test_an_argument_out_of_form_is_refused_before_any_request(tool: Tool, hub: HubFake, account: User) -> None:
    wg, task = default_wg(hub, account), uuid7()
    refused = {
        "wg": ask(tool, "x", "--task", task),
        "task": ask(tool, wg, "--task", "x"),
        "time_invalid": ask(tool, wg, "--task", task, since="yesterday"),
        "period_invalid": ask(tool, wg, "--task", task, "--until", "2026-11-01T00:00:00Z"),
    }
    assert {reason: answer["reason"] for reason, (_, answer) in refused.items()} == {key: key for key in refused}
    many = [word for _ in range(coordinatorfigures.TASKS + 1) for word in ("--task", task)]
    assert ask(tool, wg, *many)[1]["reason"] == "task"
    assert ask(tool, wg)[0] != 0
    assert bodies(hub, wg) == []


def test_a_reader_sees_them_and_a_refusal_is_passed_on(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    other, _bob, _team, wg = reader(tool, hub, tmp_path)
    assert ask(other, wg, "--task", uuid7())[1]["state"] == "computed"
    refused = ask(tool, uuid7(), "--task", uuid7())[1]
    assert (refused["error"], refused["hub_error"]) == ("hub_refused", "not_found")


@pytest.mark.parametrize(
    "answer",
    [
        [],
        {"state": "computed"},
        {"state": "computed", "asked_at": None, "computed_at": None, "figures": None},
        {"state": "computed", "asked_at": None, "computed_at": None, "figures": {"all": {}}},
        {"state": "other", "asked_at": None, "computed_at": None, "figures": None},
    ],
)
def test_an_answer_of_another_form_is_response_invalid(tool: Tool, hub: HubFake, account: User, answer: Any) -> None:
    wg = default_wg(hub, account)
    served(hub, wg, 200, answer)
    assert ask(tool, wg, "--task", uuid7())[1]["reason"] == "response_invalid"


@pytest.mark.parametrize("query", ["kennzahlen koordinator", "coordinator figures", "coordinator trial compare"])
def test_the_search_finds_it(query: str) -> None:
    assert "wg coordinator-figures" in [hit["command"] for hit in lookup.search(build_parser(), query)["results"]]


def test_the_command_is_documented() -> None:
    root = Path(__file__).parents[3]
    guide = (root / "src" / "agent_platform" / "guide.md").read_text(encoding="utf-8")
    assert "agent-platform wg coordinator-figures --wg <wg_id>" in guide
    assert "it is never a 0" in guide
