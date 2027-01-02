"""The release of one pull request or one task to merge after Review 1, in the agent tool (ADR-1153, amendment of
2026-12-30): `pr merge-after` and `task merge-after` show it without a value and set it with `review1` or `inherit`, the
hub's refusals pass through with their reason, `pr show` names who released the pull request and when, and the search
finds both commands; against the hub double. An answer outside the API shape is refused."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_platform import mergeafter

from .conftest import Tool
from .fakes.pulls import core_pull, device_link, keep_core
from .fakes.repo_overview import repos
from .hubfake import HubFake, User
from .seeding import assign_device, default_wg, new_task, reader
from .test_attention import org_of

PULL = "Example-Org/Agent#7"
KEY = PULL.lower()
AT = "2026-12-30T12:00:00.000Z"


@pytest.fixture
def org(hub: HubFake, account: User) -> str:
    """The account's organization, whose hub keeps one pull request an admin may release."""
    repos(hub).releasable = {KEY: None}
    return str(org_of(hub, default_wg(hub, account)))


def sent(hub: HubFake) -> list[Any]:
    puts = [request for request in hub.requests if request.method == "PUT" and request.path.endswith("/merge-release")]
    return [json.loads(request.raw) for request in puts]


def test_a_pull_request_is_shown_released_and_taken_back(tool: Tool, hub: HubFake, org: str, account: User) -> None:
    code, shown = tool.run("pr", "merge-after", "--pr", PULL)
    assert code == 0, shown
    assert (shown["org_id"], shown["merge_release"]["merge_after"], shown["line"]) == (
        org,
        "inherit",
        "Merge after both reviews",
    )
    assert sent(hub) == []  # without a value it only reads
    code, shown = tool.run("pr", "merge-after", "--pr", PULL, "review1", "--org", org)
    assert code == 0, shown
    released = shown["merge_release"]
    assert (released["level"], released["set_by"], released["set_at"]) == ("pull", account.id, AT)
    assert shown["line"] == (
        f"Merge after Review 1: this pull request was released by {account.id} at {AT}; Review 2 follows the merge"
    )
    code, shown = tool.run("pr", "merge-after", "--pr", PULL, "inherit")
    assert (code, shown["merge_release"]["level"], shown["line"]) == (0, None, "Merge after both reviews")
    assert sent(hub) == [{"merge_after": "review1"}, {"merge_after": "inherit"}]


def test_a_task_is_shown_released_and_taken_back(tool: Tool, hub: HubFake, org: str, account: User) -> None:
    task = new_task(tool, default_wg(hub, account))
    unset = "Not released: each pull request follows its own release, else the organization's setting"
    code, shown = tool.run("task", "merge-after", "--task", task)
    assert (code, shown["merge_release"]["merge_after"], shown["line"]) == (0, "inherit", unset)
    code, shown = tool.run("task", "merge-after", "--task", task, "review1")
    assert code == 0, shown
    assert shown["merge_release"] == {"task_id": task, "merge_after": "review1", "set_by": account.id, "set_at": AT}
    assert shown["line"].startswith(
        f"Merge after Review 1: every pull request the task created, released by {account.id}"
    )
    assert tool.run("task", "merge-after", "--task", task, "inherit")[1]["line"] == unset


@pytest.mark.parametrize("reason", ["not_core", "release_pull", "release_base", "pull_unread"])
def test_a_refusal_of_the_hub_names_its_reason_and_what_to_do(tool: Tool, hub: HubFake, org: str, reason: str) -> None:
    repos(hub).releasable = {} if reason == "not_core" else {KEY: reason}
    code, shown = tool.run("pr", "merge-after", "--pr", PULL, "review1")
    assert code != 0
    assert (shown["error"], shown["hub_error"], shown["reason"]) == (
        "hub_refused",
        "conflict",
        f"merge_release_{reason}",
    )
    assert shown["next"]
    assert repos(hub).released == {}


def test_a_member_reads_and_releases_nothing(tool: Tool, hub: HubFake, org: str, tmp_path: Path) -> None:
    member, _bob, team, wg = reader(tool, hub, tmp_path)
    task = new_task(tool, wg)
    for command in (("pr", "merge-after", "--pr", PULL, "--org", team), ("task", "merge-after", "--task", task)):
        assert member.run(*command)[0] == 0
        code, shown = member.run(*command, "review1")
        assert (code != 0, shown["hub_error"], shown["status"]) == (True, "forbidden", 403)
    assert repos(hub).released == {}


@pytest.mark.parametrize("value", ["both", "review2", "off"])
def test_no_level_asks_for_both_reviews(tool: Tool, hub: HubFake, org: str, value: str) -> None:
    assert tool.run("pr", "merge-after", "--pr", PULL, value)[0] != 0
    assert sent(hub) == []


def test_pr_show_names_the_release(tool: Tool, hub: HubFake, org: str, account: User) -> None:
    keep_core(hub, org, "Example-Org/Agent")
    core_pull(hub, org, "Example-Org/Agent", 7)
    assert tool.run("pr", "show", PULL)[1]["merge_release_line"] == "Merge after both reviews"
    assert tool.run("pr", "merge-after", "--pr", PULL, "review1")[0] == 0
    shown = tool.run("pr", "show", PULL)[1]
    assert (shown["merge_release"]["level"], shown["merge_release_error"]) == ("pull", None)
    assert f"released by {account.id} at {AT}" in shown["merge_release_line"]
    path = f"/v1/orgs/{org}/pulls/example-org/agent/7/merge-release"
    hub.hooks[("GET", path)] = lambda body, request: (503, {"error": "unavailable"})
    code, shown = tool.run("pr", "show", PULL)  # a read that fails is named and fails nothing
    assert (code, shown["merge_release"], shown["merge_release_error"]) == (0, None, "unavailable")
    assert [item["step"] for item in shown["not_read"]] == ["merge_release"]
    assert "merge_release" not in tool.run("pr", "show", PULL, "--no-status")[1]


@pytest.mark.parametrize("outcome", ["merged", "closed"])
def test_pr_show_names_the_release_of_an_ended_pull_request(
    tool: Tool, hub: HubFake, account: User, outcome: str
) -> None:
    """The outcome of the link spares the read of the row, never the release: it stands until it is taken back."""
    org, wg, _device = assign_device(tool, hub, account)
    repos(hub).releasable = {KEY: None}
    keep_core(hub, org, "Example-Org/Agent")
    device_link(hub, account, new_task(tool, wg), "Example-Org/Agent", 7, outcome=outcome, outcome_at=AT)
    assert tool.run("pr", "merge-after", "--pr", PULL, "review1")[0] == 0
    shown = tool.run("pr", "show", PULL)[1]
    assert (shown["merge_state"], shown["merge_release"]["level"]) == (outcome, "pull")
    assert f"released by {account.id} at {AT}" in shown["merge_release_line"]
    assert tool.run("pr", "merge-after", "--pr", PULL, "inherit")[0] == 0
    shown = tool.run("pr", "show", PULL)[1]
    assert (shown["merge_state"], shown["merge_release"]["level"]) == (outcome, None)
    assert shown["merge_release_line"] == "Merge after both reviews"
    # the list of the repositories that cannot be read is named too and fails nothing
    hub.hooks[("GET", f"/v1/orgs/{org}/pulls/summary")] = lambda body, request: (503, {"error": "unavailable"})
    code, shown = tool.run("pr", "show", PULL)
    assert (code, shown["merge_state"], shown["merge_release"]) == (0, outcome, None)
    assert shown["merge_release_error"] == "unavailable"


@pytest.mark.parametrize("words", [("review", "1", "merge", "release"), ("release", "merge", "after", "review", "1")])
def test_the_search_finds_both_commands(tool: Tool, words: tuple[str, ...]) -> None:
    code, found = tool.run("search", *words)
    assert code == 0, found
    assert {"pr merge-after", "task merge-after"} <= {hit["command"] for hit in found["results"]}


PULL_ANSWER: dict[str, Any] = {
    "repo": "a/b", "number": 1, "base": "develop", "merge_after": "inherit", "set_by": None, "set_at": None,
    "task": {"task_id": None, "set_by": "u", "set_at": AT}, "level": "task", "releasable": True,
}  # fmt: skip


def test_the_line_names_every_level() -> None:
    assert mergeafter.valid_pull(PULL_ANSWER)
    hidden = mergeafter.line(PULL_ANSWER)
    assert hidden == (
        f"Merge after Review 1: its task of another workgroup was released by u at {AT}; Review 2 follows the merge"
    )
    named = {**PULL_ANSWER, "task": {"task_id": "t", "set_by": "u", "set_at": AT}}
    assert "its task t was released" in str(mergeafter.line(named))
    setting = mergeafter.line({**PULL_ANSWER, "task": None, "level": "org"})
    assert setting == "Merge after Review 1: the organization's setting for develop; Review 2 follows the merge"


@pytest.mark.parametrize(
    "changed", [{"level": "wg"}, {"merge_after": "both"}, {"number": True}, {"task": {}}, {"extra": 1}]
)
def test_an_answer_outside_the_contract_is_refused(tool: Tool, hub: HubFake, org: str, changed: dict[str, Any]) -> None:
    path = f"/v1/orgs/{org}/pulls/example-org/agent/7/merge-release"
    hub.hooks[("GET", path)] = lambda body, request: (200, {**PULL_ANSWER, **changed})
    code, shown = tool.run("pr", "merge-after", "--pr", PULL)
    assert (code != 0, shown["reason"]) == (True, "response_invalid")
