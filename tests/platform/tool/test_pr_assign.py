"""`pr assign` (contracts/changes/PR-AGE-RESPONSIBLE.md): the responsible person of a task's pull request, set by hand
through `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/assignee` - against the hub double of `fakes/pulls.py`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_platform import prassign
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.pulls import device_link, index
from .hubfake import HubFake, Request, User
from .seeding import default_wg, new_task, reader

PERSON = uuid7()


def bodies(hub: HubFake) -> list[Any]:
    """The bodies of the `PUT .../assignee` requests, oldest first."""
    found = [r for r in hub.requests if r.method == "PUT" and r.path.endswith("/assignee")]
    return [json.loads(r.raw) if r.raw else None for r in found]


def test_pr_assign_sets_a_member_and_back_to_the_task(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    other, bob, org, wg = reader(tool, hub, tmp_path)
    task = new_task(tool, wg)
    link = device_link(hub, account, task, "Octo/Repo", 5)
    code, done = tool.run(
        "pr", "assign", "--task", task, "--pr", "https://github.com/octo/repo/pull/5", "--assignee", bob.id
    )
    assert code == 0, done
    assert bodies(hub) == [{"assignee_id": bob.id}]
    assert done == {
        "ok": True,
        "task_id": task,
        "url": f"{hub.origin}/o/{org}/t/{task}",
        "wg_id": wg,
        "repo": "Octo/Repo",
        "number": 5,
        "epoch": link["epoch"],
        "tag": link["tag"],
        "assignee_id": bob.id,
        "as_task": False,
    }
    assert index(hub).rows[0]["assignee_id"] == bob.id
    # `me`, and a bare number names the task's own link
    done = tool.run("pr", "assign", "--task", task, "--pr", "5", "--assignee", "me")[1]
    assert (bodies(hub)[-1], done["assignee_id"], done["as_task"]) == ({"assignee_id": account.id}, account.id, False)
    # as the task: null
    done = tool.run("pr", "assign", "--task", task, "--pr", "Octo/Repo#5", "--as-task")[1]
    assert (bodies(hub)[-1], done["assignee_id"], done["as_task"]) == ({"assignee_id": None}, None, True)
    assert index(hub).rows[0]["assignee_id"] is None
    # who may only read the workgroup is refused by the hub (task:write)
    refused = other.run("pr", "assign", "--task", task, "--pr", "Octo/Repo#5", "--as-task")[1]
    assert (refused["error"], refused["hub_error"]) == ("hub_refused", "forbidden")


@pytest.mark.parametrize("older", [False, True])
def test_pr_assign_takes_the_answer_with_and_without_the_responsible_person(
    tool: Tool, hub: HubFake, account: User, older: bool
) -> None:
    """The hub names the link's responsible person (`person_id`) beside the one set by hand while its feature
    `pulls_stale_by_person` is on; the tool takes both answers and prints the same."""
    index(hub).older_person = older
    wg = default_wg(hub, account)
    task = new_task(tool, wg)
    link = device_link(hub, account, task, "Octo/Repo", 5)
    path = f"/v1/workgroups/{wg}/pr-links/{link['epoch']}/{link['tag']}/assignee"
    for argv, held in ((("--assignee", "me"), account.id), (("--as-task",), None)):
        # the answer the hub double gives, read past the tool; as the task, the person is the task's owner
        answer = hub.route(Request("PUT", path, {}, account.id, None, b""), {"assignee_id": held})
        assert answer == (200, {"assignee_id": held} | ({} if older else {"person_id": account.id}))
        code, done = tool.run("pr", "assign", "--task", task, "--pr", "5", *argv)
        assert (code, done["assignee_id"], done["as_task"]) == (0, held, held is None), done
        assert "person_id" not in done


def test_pr_assign_refusals(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    task = new_task(tool, wg)
    other = new_task(tool, wg, "Other")
    device_link(hub, account, other, "Octo/Repo", 7)

    def run(*argv: str) -> tuple[int, dict[str, Any]]:
        return tool.run("pr", "assign", "--task", task, *argv)

    # the link is found as `pr auto-merge` finds it
    assert run("--pr", "Octo/Repo#9", "--as-task")[1]["error"] == "pr_not_linked"
    assert run("--pr", "Octo/Repo#7", "--as-task")[1]["reason"] == "linked_elsewhere"
    assert tool.run("pr", "assign", "--task", "x", "--pr", "7", "--as-task")[1]["error"] == "invalid_argument"
    device_link(hub, account, task, "Octo/Repo", 5)
    # a person that is no user ID; exactly one of --assignee and --as-task
    assert run("--pr", "5", "--assignee", "bob")[1]["error"] == "invalid_argument"
    assert run("--pr", "5")[0] != 0
    assert run("--pr", "5", "--assignee", "me", "--as-task")[0] != 0
    # a person who is no user member of the organization: refused before anything is sent, as the web client offers
    # only the members
    refused = run("--pr", "5", "--assignee", uuid7())[1]
    assert (refused["error"], refused["reason"]) == ("invalid_argument", "assignee_unknown")
    assert not bodies(hub)
    assert run("--pr", "5", "--assignee", "me")[0] == 0


def test_pr_assign_passes_on_the_hubs_refusal(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    task = new_task(tool, wg)
    link = device_link(hub, account, task, "Octo/Repo", 5)
    path = f"/v1/workgroups/{wg}/pr-links/{link['epoch']}/{link['tag']}/assignee"
    hub.hooks[("PUT", path)] = lambda body, request: (400, {"error": "request_invalid"})
    refused = tool.run("pr", "assign", "--task", task, "--pr", "5", "--assignee", "me")[1]
    assert (refused["error"], refused["hub_error"]) == ("hub_refused", "request_invalid")
    assert bodies(hub) == [{"assignee_id": account.id}]


@pytest.mark.parametrize(
    "answer",
    [
        ["x"],
        {},
        {"assignee_id": None, "extra": 1},
        {"assignee_id": "bob"},
        {"assignee_id": 1},
        {"person_id": PERSON},
        {"assignee_id": None, "person_id": None},
        {"assignee_id": None, "person_id": "bob"},
        {"assignee_id": None, "person_id": 1},
        {"assignee_id": "bob", "person_id": PERSON},
        {"assignee_id": None, "person_id": PERSON, "extra": 1},
    ],
)
def test_pr_assign_checks_the_hubs_answer(tool: Tool, hub: HubFake, account: User, answer: Any) -> None:
    wg = default_wg(hub, account)
    task = new_task(tool, wg)
    link = device_link(hub, account, task, "Octo/Repo", 5)
    path = f"/v1/workgroups/{wg}/pr-links/{link['epoch']}/{link['tag']}/assignee"
    hub.hooks[("PUT", path)] = lambda body, request: (200, answer)
    assert tool.run("pr", "assign", "--task", task, "--pr", "5", "--as-task")[1]["reason"] == "response_invalid"


def test_pr_assign_checks_the_task_first() -> None:
    with pytest.raises(PlatformError):
        prassign.pr_assign(None, "x", "5", None)  # type: ignore[arg-type]
