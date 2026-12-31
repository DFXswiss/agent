"""A task's branch lies in the repository itself whenever an account of the task may write it (HOT-33 addendum of
2026-12-31, ADR-078 addendum of 2026-12-31).

The platform starts no light checks for a pull request from a fork, so its heavy runs stay refused and the hub never
merges it. The way through a fork (`fork.route`) is therefore the last one: before a pre-check looks for a fork,
`writes_here` asks whether another record the task owner may act with writes the repository (`identity.other_writer`:
the rule of the signing identity, `keyed_writer`, in practice the organization's GitHub App enabled for the workgroup).
With one it raises `identity.WriterNeeded`, and the pre-check runs once more with that record - or is
`repo_read_only` and names it, where the reading account was chosen explicitly. Without one the fork is used as before.

It decides nothing about rights: the record found is one the task could name itself as `github_identity`, and who may
merge or change protected paths follows from the task and the paths, never from the account that wrote the branch.

A failure of the moment while it asks is no answer: the operation is held and checked again, never sent to a fork for
it (`identity.other_writer`).

**A branch that is in the own fork already stays there** (`_stays`, decided before another record is looked for), so
the open pull request of an earlier task keeps getting its commits:

- `github.push` of a commit the task made in the fork (its `github.commit` result names `fork`);
- `github.commit`, `github.push` and `github.create_pull_request` for a branch only the fork holds, or whose tip in
  the fork is a commit the task made there (a fork copies the repository's branches, so the name alone proves nothing).

A `github.create_pull_request` of a branch the repository holds and the fork does not goes nowhere near a fork: an
account chosen for the task asks GitHub for it itself, as before; it is not refused.

`github.create_branch` always makes a new branch, so it goes to the repository. The merge commit of a preparation is
decided by where the head is (`commit._merge_here`, `push._merge_here`), not here.

**The pull request that record opened** (`changes_here`): GitHub lets only the author of a pull request or an account
that may write the repository change its title, text and draft state or close it. So `github.update_pull_request` and
the state change of `github.update_issue` need the same record for a pull request it opened; one anybody else opened,
the account's own pull request from its fork among them, stays with the resolved account, and so do the labels
(`labeller`) and every issue.
"""

from __future__ import annotations

from typing import Any, cast

from agent_runner.github import fork, gitdata, identity, ops
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.operations import results
from agent_runner.operations.extensions import PrecheckRequest
from agent_runner.sync.runtime import SyncRuntime, runtime

PULL_TYPE = "github.create_pull_request"
UPDATE_TYPE = "github.update_pull_request"
ISSUE_TYPE = "github.update_issue"
CHANGE_TYPES = frozenset({UPDATE_TYPE, ISSUE_TYPE})
"""The types that change a pull request that exists (`changes_here`)."""


async def writes_here(
    request: PrecheckRequest,
    client: GitHubClient,
    repo: str,
    answer: dict[str, Any],
    *,
    branch: str | None = None,
    commit: str | None = None,
) -> None:
    """`identity.WriterNeeded` when the resolved identity may only read `repo` and another record of the task writes
    it (module docstring). `branch`: the branch the operation goes on with, None for a new one; `commit`: the commit a
    push moves it to."""
    if fork.app_writes_itself(client) or fork.may_push(answer):
        return
    # first: no writer changes where such a branch goes, so one that cannot be asked now holds nothing up
    if branch is not None and await _stays(request, client, repo, branch, commit):
        return
    if await identity.other_writer(request, repo) is None:
        return
    values = {"login": await fork.login(client), "rights": fork.rights(answer)}
    raise identity.WriterNeeded(fork.read_only(client, repo, "branch_here", **values))


async def _stays(request: PrecheckRequest, client: GitHubClient, repo: str, branch: str, commit: str | None) -> bool:
    """The operation goes on with the resolved account: the task has `branch` in the own fork, or a pull request of the
    repository's own branch needs none (module docstring). A fork that cannot be read counts as the branch's place
    only where the repository does not hold the branch: the way through the fork then names the failure."""
    if commit is not None:
        made = await _made(request, commit)
        if made is not None:
            return made.get("fork") is not None
    here = await gitdata.tip(client, repo, branch)
    try:
        found = await fork.find(client, repo, await fork.login(client))
        named = None if found is None else found.get("full_name")
        there = await gitdata.tip(client, named, branch) if isinstance(named, str) else None
    except (fork.Unreachable, fork.LookupFailed):
        return here is None
    except GitHubError as error:
        if fork.passes_on(error):
            raise
        return here is None
    if there is None:
        return here is not None and request.operation.type == PULL_TYPE and identity.current().chosen
    if here is None:
        return True
    made = await _made(request, there)
    return made is not None and made.get("fork") is not None


async def changes_here(request: PrecheckRequest, client: GitHubClient, repo: str, answer: dict[str, Any]) -> None:
    """`identity.WriterNeeded` when the resolved identity may only read `repo` and the operation changes a pull request
    the task's writing record opened (module docstring). A pull request that cannot be read is left to the executor,
    which names GitHub's answer; a failure of the moment is raised (HOT-52)."""
    if fork.app_writes_itself(client) or fork.may_push(answer) or not _changes(request, answer):
        return
    number = str(request.params["number"])
    kind = "pulls" if request.operation.type == UPDATE_TYPE else "issues"
    try:
        found = ops.obj((await client.request("GET", f"/repos/{repo}/{kind}/{number}")).data)
    except GitHubError as error:
        if fork.passes_on(error):
            raise
        return
    account = found.get("user")
    author = account.get("login") if isinstance(account, dict) else None
    if not isinstance(author, str) or (kind == "issues" and "pull_request" not in found):
        return
    writer = await identity.other_writer(request, repo)
    if writer is None or writer.login.lower() != author.lower():
        return
    values = {"login": await fork.login(client), "rights": fork.rights(answer), "author": author, "number": number}
    raise identity.WriterNeeded(fork.read_only(client, repo, "author_here", **values))


def _changes(request: PrecheckRequest, answer: dict[str, Any]) -> bool:
    """The operation changes what GitHub leaves to the author and to writers: title, text and the way back to a draft
    (`draft` false writes nothing on the device), or the state, which the role triage may change as well."""
    params = request.params
    if request.operation.type == ISSUE_TYPE:
        permissions = answer.get("permissions")
        return "state" in params and not (isinstance(permissions, dict) and permissions.get("triage") is True)
    return "title" in params or "body" in params or params.get("draft") is True


async def _made(request: PrecheckRequest, sha: str) -> dict[str, Any] | None:
    """The result of the task's `github.commit` that made `sha`, on whichever device (`results.commit_result`)."""
    session = request.session
    return await results.commit_result(
        request.context,
        request.context.pool,
        session.task_id,
        sha,
        wg_id=session.wg_id,
        storage_key=cast(SyncRuntime, runtime(request.context)).storage_key,
    )
