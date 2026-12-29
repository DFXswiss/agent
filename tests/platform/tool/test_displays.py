"""`agent_platform.displays` (ADR-3794 point 4): which entries among a pull request's checks only show something, from
the hub's answer alone; whatever the hub cannot say names none, with the reason."""

from __future__ import annotations

from typing import Any

import pytest

from agent_cli.pr_lifecycle import DISPLAY_APP
from agent_platform import displays

from .conftest import Tool
from .fakes.pulls import core_pull, index, keep_core
from .hubfake import HubFake, User
from .seeding import assign_device

HEAD = "a" * 40


def pull(*names: str, **changes: Any) -> dict[str, Any]:
    entries = [{"kind": "check_run", "name": name, "github_id": n} for n, name in enumerate(names, 1)]
    return {"head_sha": HEAD, "displays": {"app_id": displays.APP_ID, "entries": entries}, **changes}


def test_the_app_is_the_one_of_the_lifecycle() -> None:
    assert displays.APP_ID == DISPLAY_APP


def test_the_entries_are_counted_by_name() -> None:
    found = displays.of_answer(pull("due tests", "due tests", "agent/light-checks", "agent/ci"), HEAD.upper())
    # a verdict's name is never a display, whatever the answer says
    assert (found.names, found.unknown) == ({"due tests": 2, "agent/light-checks": 1}, None)


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (pull("due tests", head_sha="b" * 40), "the hub holds another head"),
        (pull(displays=None), "the hub does not know the Apps of this head's checks"),
        ({"head_sha": HEAD}, "the hub does not know the Apps of this head's checks"),
        (pull(displays={"app_id": 777, "entries": []}), "the hub's answer names no known App"),
        (pull(displays={"app_id": displays.APP_ID, "entries": [{}]}), "the hub's answer names no known App"),
        (pull(displays=[]), "the hub's answer names no known App"),
    ],
)
def test_an_incomplete_answer_names_none(answer: dict[str, Any], reason: str) -> None:
    assert displays.of_answer(answer, HEAD) == displays.Displays(unknown=reason)


def test_the_hub_is_asked_for_the_pull_request(tool: Tool, hub: HubFake, account: User) -> None:
    org, _wg, _device = assign_device(tool, hub, account)
    assert displays.read("Octo/Repo", 5, HEAD, tool.env).unknown == "the hub does not keep this repository"
    keep_core(hub, org, "Octo/Repo")
    assert displays.read("Octo/Repo", 5, HEAD, tool.env).unknown == "the hub holds no such pull request"
    core_pull(hub, org, "Octo/Repo", 5, displays=pull("due tests")["displays"])
    assert displays.read("Octo/Repo", 5, HEAD, tool.env) == displays.Displays({"due tests": 1})
    assert index(hub).core_reads[-2:] == ["summary", "pull"]


def test_without_an_account_none_is_known(tool: Tool) -> None:
    found = displays.read("Octo/Repo", 5, HEAD, tool.env)
    assert found.names == {}
    assert str(found.unknown).startswith("the hub was not asked: ")
