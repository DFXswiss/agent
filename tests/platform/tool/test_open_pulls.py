"""`pr list --open` (contracts/changes/PULLS-OPEN-ROWS.md) against the hub double: one command reads every page of
`GET /v1/orgs/{org}/pulls/open-all` and prints the rows with the person's name and the link of the task."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_hub.pulls import every
from agent_platform import openpulls, tickets
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .hubfake import HubFake, User
from .test_pulls import setup

FIXTURES = Path(__file__).resolve().parents[3] / "contracts/fixtures/api/pulls-open-all.response/valid"
SHARED = json.loads((FIXTURES / "unknown-state.json").read_text())


def served(hub: HubFake, org: str, *pages: dict[str, Any]) -> list[dict[str, str]]:
    """The hub answers `pages` one after the other; the queries it gets."""
    queries: list[dict[str, str]] = []

    def hook(_body: Any, request: Any) -> tuple[int, Any]:
        queries.append(dict(request.query))
        return 200, pages[len(queries) - 1]

    hub.hooks[("GET", f"/v1/orgs/{org}/pulls/open-all")] = hook
    return queries


def test_every_page_is_read_and_each_row_names_its_person_and_task(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    org, wg, _device, _task = setup(tool, hub, account)
    first = SHARED["pulls"][0]
    person = first["person_id"]
    nobody = {**first, "id": uuid7(), "number": 43, "task": None, "person_id": None, "unknown_reason": None}
    monkeypatch.setattr(tickets, "person_names", lambda _account, _org: {person: "Ada"})
    # the second page repeats a pull request whose place changed between the two reads
    pages = (
        {**SHARED, "pulls": [first], "more": True, "next": first["id"]},
        {**SHARED, "pulls": [first, nobody]},
    )
    queries = served(hub, org, *pages)
    command = ("pr", "list", "--org", org, "--open", "--age", "24h", "--person", person, "--no-release")
    code, found = tool.run(*command, "--repo", "Example-Org/App", "--repo", "a/b", "--not-repo", "a/c")
    assert code == 0, found
    asked = {"form": "3", "limit": "50", "kind": "feature", "age": "24h", "person": person}
    asked |= {"repo": "Example-Org/App,a/b", "not_repo": "a/c"}
    assert queries == [asked, {**asked, "after": first["id"]}]
    assert (found["count"], found["total"], found["page_size"], found["uncounted"]) == (2, None, 50, 0)
    one, other = found["pulls"]
    assert one["person"] == {"id": person, "name": "Ada"}
    assert one["task"]["url"].endswith(f"/t/{first['task']['id']}")
    assert (one["task"]["number"], one["task"]["state"]) == (17, "working")
    assert (one["state_known"], one["unknown_reason"], one["url"]) == (False, "read_failed", first["url"])
    assert (other["person"], other["task"], other["state_known"]) == (None, None, True)
    # without a filter: everybody and both kinds; `all` is the same; `me` is the user
    for more, expected in (
        ((), {"kind": "all"}),
        (("--person", "all"), {"kind": "all"}),
        (("--person", "none"), {"kind": "all", "person": "none"}),
        (("--person", "me"), {"kind": "all", "person": account.id}),
    ):
        queries = served(hub, org, SHARED)
        assert tool.run("pr", "list", "--org", org, "--open", *more)[0] == 0
        assert queries == [{"form": "3", "limit": "50", **expected}]
    queries = served(hub, org, SHARED)
    assert tool.run("pr", "list", "--wg", wg, "--open")[0] == 0
    assert queries == [{"form": "3", "limit": "50", "kind": "all", "wg": wg}]


def test_what_it_cannot_ask_for_is_refused_and_never_ignored(tool: Tool, hub: HubFake, account: User) -> None:
    org, wg, _device, task = setup(tool, hub, account)
    queries = served(hub, org)
    many = [part for number in range(openpulls.REPOS_MAX + 1) for part in ("--repo", f"a/r{number}")]
    for argv, reason in (
        (("--task", task, "--open"), "open"),
        (("--org", org, "--open", "--all"), "open"),
        (("--org", org, "--open", "--by-person"), "open"),
        (("--org", org, "--open", "--no-status"), "open"),
        (("--wg", wg, "--open", "--person", "none"), "person_wg"),
        (("--org", org, "--open", "--repo", "tool"), "repo"),
        (("--org", org, "--open", *many), "repo"),
        (("--org", org, "--age", "24h"), "open_only"),
        (("--org", org, "--not-repo", "a/b"), "open_only"),
        (("--org", org, "--no-release"), "open_only"),
    ):
        found = tool.run("pr", "list", *argv)[1]
        assert (found["error"], found["reason"]) == ("invalid_argument", reason), argv
    assert tool.run("pr", "list", "--org", org, "--open", "--person", "somebody")[1]["error"] == "invalid_argument"
    assert tool.run("pr", "list", "--org", uuid7(), "--open")[1]["error"] == "no_org"
    assert queries == []
    # a page that leads to itself ends the command
    place = SHARED["pulls"][0]["id"]
    served(hub, org, *[{**SHARED, "more": True, "next": place}] * 2)
    found = tool.run("pr", "list", "--org", org, "--open")[1]
    assert (found["error"], found["reason"]) == ("hub_refused", "response_invalid")


def test_the_search_finds_it_and_its_bounds_are_the_hubs(tool: Tool) -> None:
    for words in ("open pull requests older than list rows", "offene pull requests älter als"):
        found = tool.run("search", words)[1]
        assert found["results"][0]["command"] == "pr list", words
    assert (openpulls.PAGE, openpulls.FORM, openpulls.REPOS_MAX) == (every.OPEN_ALL_MAX, every.FORM, every.REPOS_MAX)
    assert set(openpulls.AGES) == set(every.PAGE_AGES)
