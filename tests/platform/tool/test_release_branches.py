"""The release branches in the agent tool (ADR-3800, amendment of 2026-12-29): `repo release-branches show` prints the
organization's list, `repo release-branches set` saves the whole one - an empty one only with `--none` -, the hub's
refusals pass through; against the hub double. An answer outside the API shape is refused."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from .conftest import Tool
from .fakes.repo_overview import repos
from .hubfake import HubFake, User
from .seeding import default_wg, reader
from .test_attention import org_of

SHOW = ("repo", "release-branches", "show", "--org")
SET = ("repo", "release-branches", "set", "--org")
START = ["main", "master", "staging"]


@pytest.fixture
def org(hub: HubFake, account: User) -> str:
    return str(org_of(hub, default_wg(hub, account)))


def sent(hub: HubFake) -> list[Any]:
    path = "/release-branches"
    return [json.loads(item.raw) for item in hub.requests if item.method == "PUT" and item.path.endswith(path)]


def test_the_list_is_shown_and_set_as_a_whole(tool: Tool, hub: HubFake, org: str) -> None:
    code, shown = tool.run(*SHOW, org)
    assert (code, shown["branches"], shown["set_by"]) == (0, START, None)
    code, shown = tool.run(*SET, org, "--branch", "main", "--branch", "Trunk")
    assert (code, shown["branches"]) == (0, ["main", "trunk"])
    assert tool.run(*SHOW, org) == (0, shown)
    code, shown = tool.run(*SET, org, "--none")
    assert (code, shown["branches"]) == (0, [])
    assert sent(hub) == [{"branches": ["main", "Trunk"]}, {"branches": []}]


@pytest.mark.parametrize("options", [(), ("--none", "--branch", "main")])
def test_an_empty_list_is_only_ever_said(tool: Tool, hub: HubFake, org: str, options: tuple[str, ...]) -> None:
    code, shown = tool.run(*SET, org, *options)
    assert (code != 0, shown["error"], shown["argument"]) == (True, "invalid_argument", "branch")
    assert (sent(hub), repos(hub).releases["branches"]) == ([], START)


def test_the_refusal_of_the_hub_passes_through(tool: Tool, hub: HubFake, org: str) -> None:
    code, shown = tool.run(*SET, org, "--branch", "main", "--branch", "MAIN")
    assert (code != 0, shown["hub_error"], shown["status"]) == (True, "params_invalid", 400)
    assert repos(hub).releases["branches"] == START


def test_a_member_reads_the_list_and_changes_nothing(tool: Tool, hub: HubFake, org: str, tmp_path: Path) -> None:
    member, _bob, team, _wg = reader(tool, hub, tmp_path)
    code, shown = member.run(*SET, team, "--branch", "main")
    assert (code != 0, shown["hub_error"], shown["status"]) == (True, "forbidden", 403)
    code, shown = member.run(*SHOW, team)
    assert (code, shown["branches"]) == (0, START)


def test_an_organization_without_the_setting_says_so(tool: Tool, hub: HubFake, org: str) -> None:
    repos(hub).releases = {"branches": None, "set_by": None, "set_at": None}
    code, shown = tool.run(*SHOW, org)
    assert (code, shown["branches"], shown["set_at"]) == (0, None, None)


@pytest.mark.parametrize("answer", [{}, {"branches": "main"}, {"branches": [1]}, {"branches": None}, {"set_by": 7}])
def test_an_answer_outside_the_api_is_refused(tool: Tool, hub: HubFake, org: str, answer: dict[str, Any]) -> None:
    whole = {"branches": START, "set_by": None, "set_at": "2026-12-29T12:00:00.000Z"}
    repos(hub).releases = {**whole, **answer} if answer else {}
    code, shown = tool.run(*SHOW, org)
    assert (code != 0, shown["reason"]) == (True, "response_invalid")
