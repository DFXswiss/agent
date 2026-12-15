"""`pr assignee`: the responsible person of a task's linked pull request, set by hand (contracts/changes/
PR-AGE-RESPONSIBLE.md; the web client's `setAssignee` in `web/src/core/pulls/links.ts` and "Responsible" in the details
of a row of the pulls screen).

- `pr assignee --task <task> --pr <owner/name#n | address | n> --member <user id | me>`: the link follows this person
  (`PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/assignee {assignee_id}`, `task:write`); the person is a user member
  of the task's organization (`tickets.assignee_id`, `invalid_argument` with `reason: assignee_unknown` otherwise, as
  the web client offers only the members), checked before anything is sent.
- `--as-task` sends `{assignee_id: null}`: the link follows the responsible person of its task again.

The link is found as `pr auto-merge` finds it (`automerge.task_link`). The answer is the person the link holds now as
the hub answered it (`{assignee_id}`: null or a user ID, `response_invalid` otherwise, as the web client checks it).
"""

from __future__ import annotations

import argparse
from typing import Any

from agent_platform import pulls, tickets, weblinks
from agent_platform.account import Account, unverified
from agent_platform.automerge import task_link
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.orgs import find_org
from agent_runner.crypto.ids import is_uuid7


def pr_assignee(account: Account, task: str, ref: str, member: str | None) -> dict[str, Any]:
    """Set the responsible person of the task's link to the pull request (`member` None: as the task again)."""
    task = uuid_argument(task)
    link = task_link(account, task, ref)
    org = str(link.get("org_id") or find_org(account, str(link["wg_id"])))
    assignee = None if member is None else tickets.assignee_id(account, org, member)
    target = f"/v1/workgroups/{segment(link['wg_id'])}/pr-links/{link['epoch']}/{segment(link['tag'])}/assignee"
    answer = account.call("PUT", target, {"assignee_id": assignee})
    if (
        not isinstance(answer, dict)
        or "assignee_id" not in answer
        or not (answer["assignee_id"] is None or is_uuid7(answer["assignee_id"]))
    ):
        raise unverified("response_invalid")
    return {
        "task_id": task,
        "url": weblinks.task_url(account, org, task),
        "wg_id": link["wg_id"],
        "repo": link["repo"],
        "number": link["number"],
        "epoch": link["epoch"],
        "tag": link["tag"],
        "assignee_id": answer["assignee_id"],
    }


def _run(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    if args.member is None and not args.as_task:
        raise PlatformError("invalid_argument", reason="member_or_as_task")
    return pr_assignee(account, args.task, args.pr, None if args.as_task else args.member)


def register(tree: Tree) -> None:
    group = tree.group("pr", "pull requests linked to tasks")
    sub = tree.command(
        group,
        "assignee",
        _run,
        "the responsible person of a task's pull request, set by hand: a member of the organization, or as the task"
        " again (--as-task)",
        writes=True,
        example="agent-platform pr assignee --task <task_id> --pr <owner>/<name>#<n> --member <user_id>",
        words="zuständig verantwortlich person zuweisen pullrequest responsible assignee assign person member",
        then="agent-platform pr responsible <owner>/<name>#<n>",
    )
    sub.add_argument("--task", required=True, help="the task the pull request is linked to")
    sub.add_argument("--pr", required=True, help=f"{pulls.PULL_HELP}, or the number of one of the task's links")
    person = sub.add_mutually_exclusive_group()
    person.add_argument("--member", help="the responsible person: a user ID of the organization, or me")
    person.add_argument("--as-task", action="store_true", help="follow the responsible person of the task again")
