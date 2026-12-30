"""`pr name --wg` (contracts/changes/PR-LINK-PULLS.md, ADR-1316 D-2): the tool opens the workgroup's open links with the
user's key and names their pull requests to the hub (`POST /v1/workgroups/{wg}/pr-links/pulls`) - against the hub
double of `fakes/pulls.py`, with the route recorded here."""

from __future__ import annotations

from typing import Any

import pytest

from .conftest import Tool
from .fakes.pulls import device_link
from .hubfake import HubFake, Request, User
from .seeding import default_wg, new_task

PATH = r"/v1/workgroups/(?P<wg>[0-9a-f-]+)/pr-links/pulls"


def install(hub: HubFake, answer: Any = None) -> list[dict[str, Any]]:
    """The route as the hub answers it: one count per item (all `named` unless `answer`); the bodies it received."""
    bodies: list[dict[str, Any]] = []

    def name(request: Request, body: dict[str, Any], wg: str) -> tuple[int, Any]:
        bodies.append(body)
        found = {"named": len(body["items"]), "unchanged": 0, "kept": 0, "no_link": 0}
        return 200, found if answer is None else answer

    hub.add_route("POST", PATH, name)
    return bodies


def test_pr_name_names_every_opened_link_and_counts_the_rest(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    task = new_task(tool, wg)
    opened = device_link(hub, account, task, "Octo/Repo", 5)
    opened.update(state="unknown", state_reason="not_tied")  # a link without a name is no open one for the hub
    device_link(hub, account, task, "Octo/Repo", 6, sealed=False)  # an older runner's link: nothing to open
    bodies = install(hub)
    code, done = tool.run("pr", "name", "--wg", wg)
    assert code == 0, done
    assert bodies == [{"items": [{"epoch": opened["epoch"], "tag": opened["tag"], "repo": "Octo/Repo", "number": 5}]}]
    assert {key: done[key] for key in ("open_links", "sent", "named", "unchanged", "kept", "no_link")} == {
        "open_links": 2,
        "sent": 1,
        "named": 1,
        "unchanged": 0,
        "kept": 0,
        "no_link": 0,
    }
    assert (done["unavailable"], done["locked"], done["unverified"]) == (1, 0, 0)


def test_pr_name_counts_a_locked_and_an_unverified_link_and_sends_neither(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """A link of an epoch whose key the user does not hold is `locked`; one whose sealed body names another pull request
    than its tag is left out and counted `unverified`; neither is sent."""
    wg = default_wg(hub, account)
    task = new_task(tool, wg)
    opened = device_link(hub, account, task, "Octo/Repo", 5)
    locked = device_link(hub, account, task, "Octo/Repo", 6)
    locked["epoch"] += 7  # an epoch the user holds no key of
    dropped = device_link(hub, account, task, "Octo/Repo", 7)
    dropped["sealed"] = opened["sealed"]  # the body of another link: it does not verify against this tag
    bodies = install(hub)
    code, done = tool.run("pr", "name", "--wg", wg)
    assert code == 0, done
    assert bodies == [{"items": [{"epoch": opened["epoch"], "tag": opened["tag"], "repo": "Octo/Repo", "number": 5}]}]
    assert (done["open_links"], done["sent"], done["named"]) == (3, 1, 1)
    assert (done["locked"], done["unavailable"], done["unverified"]) == (1, 0, 1)


@pytest.mark.parametrize(
    "answer",
    [
        {"named": -1, "unchanged": 0, "kept": 0, "no_link": 0},
        {"named": 1},
        {"named": True, "unchanged": 0, "kept": 0, "no_link": 0},
    ],
)
def test_pr_name_refuses_an_answer_of_another_form(tool: Tool, hub: HubFake, account: User, answer: Any) -> None:
    wg = default_wg(hub, account)
    device_link(hub, account, new_task(tool, wg), "Octo/Repo", 5)
    install(hub, answer)
    code, done = tool.run("pr", "name", "--wg", wg)
    assert code != 0
    assert (done["error"], done["reason"]) == ("hub_refused", "response_invalid")
