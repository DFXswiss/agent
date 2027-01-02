"""`pr show` names what a merge on its way waits for (ADR-1660 section 4, `agent_platform.mergewait`): the reason of the
hub's waiting merge request and since when it waits. No other link costs a read, and a read that fails never fails the
command."""

from __future__ import annotations

from typing import Any

import pytest

from .conftest import Tool
from .fakes.pulls import device_link, index
from .hubfake import HubFake, User
from .seeding import default_wg, new_task
from .test_auto_merge import MERGE
from .test_merge_requests import request, serve

SINCE = "2027-01-02T15:35:04.000Z"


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


def test_pr_show_names_the_reason_and_since_when_the_request_waits(tool: Tool, hub: HubFake, path: str) -> None:
    waiting = request(reason="base_session", created_at=SINCE)
    serve(hub, "GET", path, 200, {"requests": [waiting], "cut": False})
    [link] = _shown(tool)["links"]
    assert link["merge_request"] == {
        "id": waiting["id"],
        "state": "queued",
        "reason": "base_session",
        "created_at": SINCE,
    }
    assert link["auto_merge_line"] == "Auto-merge: merging - base_session, waits since 2027-01-02 15:35 UTC"
    [asked] = [each for each in hub.requests if each.path == path]
    assert asked.query == {"repo": "Octo/Repo", "number": "5", "state": "live", "limit": "1"}


@pytest.mark.parametrize(
    ("changes", "line"),
    [
        ({"reason": "facts_pending", "created_at": "yesterday"}, "Auto-merge: merging - facts_pending"),
        ({"reason": None}, "Auto-merge: merging"),
        ({"reason": "Free text"}, "Auto-merge: merging"),
    ],
)
def test_pr_show_names_only_what_reads(
    tool: Tool, hub: HubFake, path: str, changes: dict[str, Any], line: str
) -> None:
    serve(hub, "GET", path, 200, {"requests": [request(**changes)], "cut": False})
    [link] = _shown(tool)["links"]
    assert link["auto_merge_line"] == line


@pytest.mark.parametrize("rows", [[], "x", ["x"], [{"reason": "base_session"}]])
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
