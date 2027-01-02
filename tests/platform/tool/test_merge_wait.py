"""`pr show` names what a merge on its way waits for (ADR-1660 section 4, `agent_platform.mergewait`): the reason of the
hub's waiting merge request and the pull request it waits behind, since when, and when its turn comes at the latest. No
other link costs a read, and a read that fails never fails the command."""

from __future__ import annotations

from typing import Any

import pytest

from agent_platform import mergewait

from .conftest import Tool
from .fakes.pulls import device_link, index
from .hubfake import HubFake, User
from .seeding import default_wg, new_task
from .test_auto_merge import MERGE
from .test_merge_requests import request, serve

BEHIND = {
    "number": 7,
    "since": "2027-01-02T15:34:17.000Z",
    "waits_since": "2027-01-02T15:35:04.000Z",
    "turn_by": "2027-01-02T16:05:04.000Z",
}
WORDS = (
    "Auto-merge: merging - base_place: waits behind #7, which goes first since 2027-01-02 15:34 UTC; waits since"
    " 2027-01-02 15:35 UTC, its turn comes by 2027-01-02 16:05 UTC at the latest"
)


@pytest.fixture
def path(tool: Tool, hub: HubFake, account: User) -> str:
    """The list of the merge requests of a workgroup whose link `Octo/Repo#5` is `merging`."""
    wg = default_wg(hub, account)
    device_link(hub, account, new_task(tool, wg), "Octo/Repo", 5)
    index(hub).rows[0]["auto_merge"] = {**MERGE, "state": "merging", "reason": None}
    return f"/v1/workgroups/{wg}/merge-requests"


def _shown(tool: Tool) -> dict[str, Any]:
    status, answer = tool.run("pr", "show", "Octo/Repo#5", "--no-status")
    assert status == 0, answer
    return dict(answer)


def test_pr_show_names_who_goes_first_and_when_the_turn_comes(tool: Tool, hub: HubFake, path: str) -> None:
    waiting = request(reason="base_place", waits_behind={**BEHIND, "later": "kept out"})
    serve(hub, "GET", path, 200, {"requests": [waiting], "cut": False})
    [link] = _shown(tool)["links"]
    assert link["merge_request"] == {
        "id": waiting["id"],
        "state": "queued",
        "reason": "base_place",
        "waits_behind": BEHIND,
    }
    assert link["auto_merge_line"] == WORDS
    [asked] = [each for each in hub.requests if each.path == path]
    assert asked.query == {"repo": "octo/repo", "number": "5", "state": "live", "limit": "1"}


@pytest.mark.parametrize(
    ("changes", "line"),
    [
        ({"reason": "facts_pending"}, "Auto-merge: merging - facts_pending"),
        ({"reason": "base_place", "waits_behind": {"number": 7}}, "Auto-merge: merging - base_place"),
        ({"reason": None}, "Auto-merge: merging"),
        ({"reason": "Free text"}, "Auto-merge: merging"),
    ],
)
def test_pr_show_names_the_reason_alone_without_one_ahead(
    tool: Tool, hub: HubFake, path: str, changes: dict[str, Any], line: str
) -> None:
    serve(hub, "GET", path, 200, {"requests": [request(**changes)], "cut": False})
    [link] = _shown(tool)["links"]
    assert link["auto_merge_line"] == line
    assert link["merge_request"]["waits_behind"] is None


@pytest.mark.parametrize("rows", [[], "x", ["x"], [{"reason": "base_place"}]])
def test_pr_show_without_a_request_it_can_read_keeps_the_line(tool: Tool, hub: HubFake, path: str, rows: Any) -> None:
    serve(hub, "GET", path, 200, {"requests": rows, "cut": False})
    [link] = _shown(tool)["links"]
    assert (link["merge_request"], link["auto_merge_line"]) == (None, "Auto-merge: merging")


def test_a_refused_read_is_named_and_fails_nothing(tool: Tool, hub: HubFake, path: str) -> None:
    serve(hub, "GET", path, 403, {"error": "forbidden"})
    shown = _shown(tool)
    assert shown["links"][0]["merge_request"] is None
    assert [item["step"] for item in shown["not_read"]] == ["merge_request"]


@pytest.mark.parametrize("merge", [None, MERGE])
def test_a_link_that_is_not_merging_costs_no_read(
    tool: Tool, hub: HubFake, path: str, merge: dict[str, Any] | None
) -> None:
    index(hub).rows[0]["auto_merge"] = merge
    [link] = _shown(tool)["links"]
    assert "merge_request" not in link
    assert path not in [each.path for each in hub.requests]


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {**BEHIND, "number": 0},
        {**BEHIND, "number": True},
        {**BEHIND, "number": "7"},
        {**BEHIND, "since": "yesterday"},
        {**BEHIND, "turn_by": None},
        {key: value for key, value in BEHIND.items() if key != "turn_by"},
    ],
)
def test_what_is_no_waits_behind(bad: object) -> None:
    assert mergewait.is_behind(BEHIND)
    assert not mergewait.is_behind(bad)
