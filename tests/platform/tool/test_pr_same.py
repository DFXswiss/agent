"""`pr same --wg` (contracts/changes/PR-LINK-SAME.md): the command through the tool's parser and its whole path - the
organization of the workgroup (`find_org`), its open and unknown links page by page (`pulls.raw_pages`), the rows opened
with the user's keys - against the hub double, whose answers alone stand in for the hub. A pull request linked under
two key epochs is named with its tags under every epoch the user holds in one `POST .../pr-links/same`; only tags
leave the tool."""

from __future__ import annotations

from typing import Any

import pytest

from agent_platform import pulls
from agent_runner.crypto.log.state import WG

from .conftest import Tool
from .fakes.pulls import device_link, index, listed
from .hubfake import HubFake, Request, User
from .seeding import new_task
from .teams import assign, private_org

SAME = r"/v1/workgroups/(?P<wg>[0-9a-f-]+)/pr-links/same"


def rotated(tool: Tool, hub: HubFake, wg: str) -> None:
    """A rotation of the workgroup key: a device assigned and unassigned again, so the workgroup has epoch 2."""
    device, _seq = assign(tool, hub, wg)
    code, unassigned = tool.run("device", "unassign", "--wg", wg, "--device", device)
    assert code == 0, unassigned
    assert {"scope": WG, "scope_id": wg, "epoch": 2} in unassigned["rotated"]


def named(hub: HubFake) -> list[tuple[str, Any]]:
    """The hub's answer to `POST .../pr-links/same`; every request it got, with the workgroup of its path."""
    found: list[tuple[str, Any]] = []

    def same(request: Request, body: Any, wg: str) -> tuple[int, Any]:
        found.append((wg, body))
        return 200, {"changed": len(body["places"]) - 1}

    hub.add_route("POST", SAME, same)
    return found


@pytest.fixture
def few_per_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """One link a page, so the command reads the open list through its cursor."""
    monkeypatch.setattr(pulls, "PAGE", 1)


def test_the_tags_of_a_pull_request_linked_under_two_epochs_are_named(
    tool: Tool, hub: HubFake, account: User, few_per_page: None
) -> None:
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    task = new_task(tool, wg)
    before = device_link(hub, account, task, "Octo/Repo", 5)
    device_link(hub, account, task, "Octo/Other", 6)
    rotated(tool, hub, wg)
    after = device_link(hub, account, task, "Octo/Repo", 5)
    before.update(state="unknown", state_reason="not_tied")  # nobody named the older link to the hub
    assert (before["epoch"], after["epoch"]) == (1, 2)
    requests = named(hub)
    code, found = tool.run("pr", "same", "--wg", wg)
    assert code == 0, found
    assert found == {
        "ok": True,
        "wg_id": wg,
        "pulls": [{"repo": "octo/repo", "number": 5, "open_links": 2, "changed": 1}],
        "unopened": 0,
        "dry_run": False,
    }
    # the open links and the unknown ones were read whole, one link a page, each after the cursor of the one before
    queries = [(query["state"], query.get("cursor")) for query in index(hub).list_queries]
    assert queries == [("open", None), ("open", "1"), ("unknown", None)]
    # one request with the tags of the pull request under both epochs, newest first; no repository or number
    assert requests == [(wg, {"places": [{"epoch": 2, "tag": after["tag"]}, {"epoch": 1, "tag": before["tag"]}]})]
    assert "octo" not in str(requests).lower()


def test_a_link_whose_state_changes_between_the_two_lists_is_counted_once(
    tool: Tool, hub: HubFake, account: User
) -> None:
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    row = listed(device_link(hub, account, new_task(tool, wg), "Octo/Repo", 5))
    both: dict[str, Any] = {"items": [row], "next_cursor": None, "titles": {}}
    hub.hooks[("GET", f"/v1/workgroups/{wg}/pr-links")] = lambda body, request: (200, both)
    requests = named(hub)
    code, found = tool.run("pr", "same", "--wg", wg)
    assert code == 0, found
    assert (found["pulls"], found["unopened"], requests) == ([], 0, [])


def test_a_dry_run_sends_nothing_and_a_single_link_is_left_alone(
    tool: Tool, hub: HubFake, account: User, few_per_page: None
) -> None:
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    task = new_task(tool, wg)
    device_link(hub, account, task, "Octo/Repo", 5)
    rotated(tool, hub, wg)
    device_link(hub, account, task, "Octo/Repo", 5)
    device_link(hub, account, task, "Octo/Other", 6)
    requests = named(hub)
    code, found = tool.run("pr", "same", "--wg", wg, "--dry-run")
    assert code == 0, found
    assert found["pulls"] == [{"repo": "octo/repo", "number": 5, "open_links": 2, "changed": None}]
    assert found["dry_run"] is True
    assert requests == []


def test_a_row_the_account_cannot_open_is_counted_and_left_alone(
    tool: Tool, hub: HubFake, account: User, few_per_page: None
) -> None:
    """A link registered without its sealed body (an older runner) names no pull request for the tool: it is counted in
    `unopened` and never named; the hub's answer without a figure (`changed` null) is passed on as null."""
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    task = new_task(tool, wg)
    device_link(hub, account, task, "Octo/Repo", 5)
    device_link(hub, account, task, "Octo/Hidden", 7, sealed=False)
    rotated(tool, hub, wg)
    device_link(hub, account, task, "Octo/Repo", 5)
    requests: list[Any] = []

    def same(request: Request, body: Any, wg: str) -> tuple[int, Any]:
        requests.append(body)
        return 200, {"changed": None}

    hub.add_route("POST", SAME, same)
    code, found = tool.run("pr", "same", "--wg", wg)
    assert code == 0, found
    assert found["unopened"] == 1
    assert found["pulls"] == [{"repo": "octo/repo", "number": 5, "open_links": 2, "changed": None}]
    assert len(requests) == 1
