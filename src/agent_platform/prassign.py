"""`pr assign`: the responsible person of a task's pull request, set by hand (contracts/changes/PR-AGE-RESPONSIBLE.md;
the web client's `setAssignee` in `web/src/core/pulls/links.ts` and "Responsible" in the details of a row of the pulls
screen).

    pr assign --task <task> --pr <owner/name#n | address | n> --assignee <user id | me>
    pr assign --task <task> --pr <owner/name#n | address | n> --as-task

The link is found as `pr auto-merge` finds it (`automerge.task_link`: its tag under every epoch the user holds of the
task's workgroup, a bare number among the task's own links). The person is a user member of the task's organization -
`me` is the user's own - checked against the organization's log before anything is sent (`invalid_argument` with
`reason: assignee_unknown` otherwise, as the web client offers only the members; `tickets.assignee_id`). The tool sends
`PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/assignee` `{assignee_id}` (`task:write`): that user ID or, with
`--as-task`, null, so the link follows the responsible person of its task again. The hub checks the person once more
(`400 request_invalid`) and answers `{assignee_id}`, the person the link holds now (null or a user ID), and while its
feature `pulls_stale_by_person` is on also `person_id`, the responsible person of the link by the hub's rule (a user ID,
never null; contracts/changes/PR-STALE-BY-PERSON.md). The tool checks that answer (`_held`: these fields in this form,
nothing else) and decides nothing itself.
"""

from __future__ import annotations

import argparse
from typing import Any

from agent_platform import automerge, pulls, tickets, weblinks
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.orgs import find_org
from agent_runner.crypto.ids import is_uuid7


def _held(answer: Any) -> str | None:
    """The person the link holds now as the hub answers it (`workgroup-pr-link-assignee-put.response`, module
    docstring), else `response_invalid`."""
    if not isinstance(answer, dict) or not {"assignee_id"} <= set(answer) <= {"assignee_id", "person_id"}:
        raise unverified("response_invalid")
    held = answer["assignee_id"]
    if not (held is None or is_uuid7(held)):
        raise unverified("response_invalid")
    if "person_id" in answer and not is_uuid7(answer["person_id"]):
        raise unverified("response_invalid")
    return None if held is None else str(held)


def pr_assign(account: Account, task: str, ref: str, assignee: str | None) -> dict[str, Any]:
    """Set the responsible person of the task's link to the pull request (module docstring; `assignee` None: as the
    task again)."""
    task = uuid_argument(task)
    link = automerge.task_link(account, task, ref)
    org = str(link.get("org_id") or find_org(account, str(link["wg_id"])))
    person = tickets.assignee_id(account, org, assignee)
    target = f"/v1/workgroups/{segment(link['wg_id'])}/pr-links/{link['epoch']}/{segment(link['tag'])}/assignee"
    held = _held(account.call("PUT", target, {"assignee_id": person}))
    return {
        "task_id": task,
        "url": weblinks.task_url(account, org, task),
        "wg_id": link["wg_id"],
        "repo": link["repo"],
        "number": link["number"],
        "epoch": link["epoch"],
        "tag": link["tag"],
        "assignee_id": held,
        "as_task": held is None,
    }


def _assign(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return pr_assign(account, args.task, args.pr, args.assignee)


def register(tree: Tree) -> None:
    group = tree.group("pr", "pull requests linked to tasks")
    sub = tree.command(
        group,
        "assign",
        _assign,
        "the responsible person of a task's pull request, set by hand: a member of the organization, or as the task"
        " (the task's responsible person)",
        writes=True,
        example="agent-platform pr assign --task <task_id> --pr <owner>/<name>#<n> --assignee <user_id>",
        words="zuständig verantwortlich person zuweisen pullrequest responsible assign assignee owner as task member",
        then="agent-platform pr list --task <task_id>",
    )
    sub.add_argument("--task", required=True, help="the task the pull request is linked to")
    sub.add_argument("--pr", required=True, help=f"{pulls.PULL_HELP}, or the number of one of the task's links")
    person = sub.add_mutually_exclusive_group(required=True)
    person.add_argument("--assignee", help="the responsible person: a user ID of the organization, or me")
    person.add_argument(
        "--as-task", action="store_true", help="no person of its own: the responsible person of the link's task"
    )
