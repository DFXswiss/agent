"""`pr assignee` (contracts/changes/PR-AGE-RESPONSIBLE.md): the responsible person of a task's linked pull request, set
by hand to a member of the organization or back to the task's, with the body and the checks of the web client's
`setAssignee` - against the hub double of `fakes/pulls.py`."""

from __future__ import annotations

import json
from typing import Any

import pytest

from agent_platform import prassignee
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.pulls import device_link, index
from .hubfake import HubFake, User
from .seeding import default_wg, new_task, private_org


def sent(hub: HubFake) -> list[Any]:
    """The bodies of every `PUT .../assignee`, oldest first."""
    found = [r for r in hub.requests if r.method == "PUT" and r.path.endswith("/assignee")]
    return [json.loads(r.raw) if r.raw else None for r in found]


def test_pr_assignee_sets_a_member_and_back_to_the_task(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    task = new_task(tool, wg)
    link = device_link(hub, account, task, "Octo/Repo", 5)
    code, done = tool.run(
        "pr", "assignee", "--task", task, "--pr", "https://github.com/octo/repo/pull/5", "--member", account.id
    )
    assert code == 0, done
    assert sent(hub) == [{"assignee_id": account.id}]
    assert (done["task_id"], done["wg_id"], done["repo"], done["number"]) == (task, wg, "Octo/Repo", 5)
    assert (done["epoch"], done["tag"], done["assignee_id"]) == (link["epoch"], link["tag"], account.id)
    assert done["url"] == f"{hub.origin}/o/{private_org(hub, account)}/t/{task}"
    assert index(hub).rows[0]["assignee_id"] == account.id
    # `me` is the user of the tool; a bare number names the task's own link
    assert tool.run("pr", "assignee", "--task", task, "--pr", "5", "--member", "me")[1]["assignee_id"] == account.id
    back = tool.run("pr", "assignee", "--task", task, "--pr", "Octo/Repo#5", "--as-task")[1]
    assert back["assignee_id"] is None
    assert sent(hub)[1:] == [{"assignee_id": account.id}, {"assignee_id": None}]
    assert index(hub).rows[0]["assignee_id"] is None


def test_pr_assignee_refuses_before_sending(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    task = new_task(tool, wg)
    other = new_task(tool, wg, "Other")
    device_link(hub, account, task, "Octo/Repo", 5)
    device_link(hub, account, other, "Octo/Repo", 7)

    def refused(*argv: str) -> dict[str, Any]:
        return tool.run("pr", "assignee", "--task", task, *argv)[1]

    # anyone but a user member of the organization: the web client offers only the members
    unknown = refused("--pr", "Octo/Repo#5", "--member", uuid7())
    assert (unknown["error"], unknown["reason"]) == ("invalid_argument", "assignee_unknown")
    assert refused("--pr", "Octo/Repo#5", "--member", "nobody")["error"] == "invalid_argument"
    assert refused("--pr", "Octo/Repo#5")["reason"] == "member_or_as_task"
    assert tool.run("pr", "assignee", "--task", task, "--pr", "5", "--member", "me", "--as-task")[0] != 0
    assert refused("--pr", "Octo/Repo#9", "--as-task")["error"] == "pr_not_linked"
    elsewhere = refused("--pr", "Octo/Repo#7", "--as-task")
    assert (elsewhere["reason"], elsewhere["tasks"]) == ("linked_elsewhere", [other])
    assert tool.run("pr", "assignee", "--task", "x", "--pr", "5", "--as-task")[1]["error"] == "invalid_argument"
    assert sent(hub) == []


def test_pr_assignee_answers_of_the_hub(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    task = new_task(tool, wg)
    link = device_link(hub, account, task, "Octo/Repo", 5)
    path = f"/v1/workgroups/{wg}/pr-links/{link['epoch']}/{link['tag']}/assignee"
    hub.hooks[("PUT", path)] = lambda body, request: (403, {"error": "forbidden"})
    refused = tool.run("pr", "assignee", "--task", task, "--pr", "Octo/Repo#5", "--as-task")[1]
    assert (refused["error"], refused["hub_error"]) == ("hub_refused", "forbidden")
    for answer in ({"assignee_id": "x"}, {"assignee_id": 1}, {}, ["x"]):

        def served(body: Any, request: Any, answer: Any = answer) -> tuple[int, Any]:
            return 200, answer

        hub.hooks[("PUT", path)] = served
        done = tool.run("pr", "assignee", "--task", task, "--pr", "Octo/Repo#5", "--as-task")[1]
        assert done["reason"] == "response_invalid", answer
    with pytest.raises(PlatformError):
        prassignee.pr_assignee(None, "x", "5", None)  # type: ignore[arg-type]
