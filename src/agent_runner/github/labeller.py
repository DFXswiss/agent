"""Who writes the label `ci` and the gate's dispatch: the company App `dfx-agent` where the author's account may not
(the production incident of 2026-12-22, #1920, #1924, #1925, #1952, #2010).

A pull request's author whose GitHub account holds only the role read in the repository (a contributor through a fork)
may comment, but GitHub refuses that account the label (`POST /repos/{r}/issues/{n}/labels`: `403`) and silently drops
the labels of `PATCH /repos/{r}/issues/{n}`; the dispatch of the gate (`POST /actions/workflows/{id}/dispatches`) needs
write as well. The platform's own label `ci` of a Review 1 (`comments.label_first`, ADR-1145) therefore never reached
GitHub, and the Review 1 comment was never posted.

- `labeller(ctx, client, repo, always=...)`: the client that writes labels and the gate's dispatch for an operation -
  the operation's own client when it already is an App's (`client.company_app`) or, unless `always`, when its account
  may label (`may_label`: `permissions.triage`, `push`, `maintain` or `admin` of `GET /repos/{r}`); else a client of
  the company App whose installation names the repository's owner (`approval_gate.apps`, `approval_gate.app_for`, the
  same records the approval gate writes with, ADR-681), opened for `LABEL_TYPE` (`app.WANTED`: `issues` and
  `pull_requests` write, `actions` write for the gate). Without such an App on the device the operation's own client
  writes, as before. `github.comment` asks with `always` (the owner's decision of 2026-12-22: the label of the
  platform's Review 1 is the App's), `github.update_pull_request` without it.
- `who` names the writer in the log lines and in a refusal (`refused`): the App's slug, or `author`.
- `refused(step, who, error)`: the operation's failure of a refused step, `<step> refused by <who>: HTTP <status>
  (<kind>): <GitHub's message>`, secrets masked (`ops.refused_text`); a retryable failure stays a `GitHubError`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from agent_runner.github import app, ops
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.operations.extensions import OperationContext, OperationFailed

LABEL_TYPE = "github.label"
"""The type of the App client that writes labels (`app.WANTED`); no operation of this type exists."""
AUTHOR = "author"
WRITE_ROLES = ("triage", "push", "maintain", "admin")


async def may_label(client: GitHubClient, repo: str) -> bool:
    """The account of `client` may label the repository's issues and pull requests (`GET /repos/{r}`: one of
    `WRITE_ROLES` in its `permissions`); a repository that does not read is no right (a retryable failure is raised)."""
    try:
        data = ops.obj((await client.request("GET", f"/repos/{repo}")).data)
    except GitHubError as error:
        if error.retryable:
            raise
        return False
    found = data.get("permissions")
    return isinstance(found, dict) and any(found.get(role) is True for role in WRITE_ROLES)


async def company_app(context: Any, repo: str) -> app.App | None:
    """The company App whose installation names the owner of `repo` (`approval_gate.app_for`), else None - also when
    the device's records cannot be read (the author's account writes then, as before; logged)."""
    from agent_runner.github import approval_gate  # noqa: PLC0415 - approval_gate imports the executors' modules

    try:
        found = await approval_gate.apps(context)
    except Exception as exc:  # no store of records on this device: the author's account writes
        context.log.write(f"runner.github labeller apps_unreadable error={type(exc).__name__}\n")
        return None
    return approval_gate.app_for(found, repo.split("/", 1)[0])


@asynccontextmanager
async def labeller(
    ctx: OperationContext, client: GitHubClient, repo: str, *, always: bool = False
) -> AsyncIterator[tuple[GitHubClient, str]]:
    """The client that writes labels and the gate's dispatch, and who it is (module docstring)."""
    if client.company_app is not None:
        yield client, client.company_app
        return
    if not always and await may_label(client, repo):
        yield client, AUTHOR
        return
    found = await company_app(ctx.context, repo)
    if found is None:
        ctx.context.log.write(f"runner.github labeller operation_id={ctx.operation.id} app=none\n")
        yield client, AUTHOR
        return
    async with ops.app_client(ctx.context, found, app.Scope(LABEL_TYPE, repo)) as made:
        yield made, found.slug


def refused(step: str, who: str, error: GitHubError) -> GitHubError | OperationFailed:
    """The failure of a refused step (module docstring): a retryable `GitHubError` as it is, else `upstream_error`
    whose message names the step, the writer, the status and GitHub's message."""
    if error.retryable:
        return error
    detail = ops.refused_text(error).removeprefix(ops.REFUSED + ": ")
    text = ops.printable_cut(f"{step} refused by {who}: {detail}")
    return OperationFailed("upstream_error", message=text)
