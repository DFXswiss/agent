"""Executor `github.create_branch` (05-runner.md section 12.1, 03-api.md section 9).

`from` is resolved to a commit: a full SHA (40 or 64 digits, `rules.FULL_SHA_RE`) is used as it is - also 40 digits in a
SHA-256 repository, where they are no full ID and `POST .../git/refs` refuses them; a branch name over the Git protocol
(`gitdata.tip`); a short SHA through `GET /repos/{r}/commits/{from}`, which only GitHub can complete (an unknown name or
SHA is `not_found`). Then the branch is created with a push of the ref alone (`gitsend.move`, ADR-370 addendum of
2026-12-26), else with `POST /repos/{r}/git/refs {ref: refs/heads/<branch>, sha}`. A branch that exists already (GitHub:
`409`, or `422` "Reference already exists") is `branch_exists` (not retryable) - except on a retry of this operation
when the branch points at exactly the resolved commit: the earlier attempt created it and only its answer was lost.

An identity that may only read the repository creates the branch in its fork (the pre-check's `fork`, HOT-33):
`from` is resolved in the repository, the fork is created when it has none yet (`fork.ensure`), a `from` that names a
branch is brought to the repository's state in the fork first (`fork.sync`, merge-upstream), and the branch is created
in the fork at the repository's commit. The result names the fork (`fork`) and what will not run for it
(`fork_notice`). The pre-check takes that way only while the hub names no account that writes the repository
(`branch_home.writes_here`).

A company account's GitHub App (ADR-681 section 2) creates a branch whose files below `.github/workflows/` differ from
the default branch with a token that holds `workflows: write` (`push.app_widens_new_ref`, `ops.widened_client`).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.github import fork, gitdata, gitsend, ops, push
from agent_runner.github.client import GitHubClient, GitHubError, refused_here
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.operations.rules import FULL_SHA_RE, SHA_RE

EXISTS_TEXT = "reference already exists"


async def resolve(client: GitHubClient, repo: str, source: str) -> str:
    """The commit SHA of a branch name or (short) SHA."""
    if FULL_SHA_RE.fullmatch(source):
        return source
    if SHA_RE.fullmatch(source):
        answer = await client.request("GET", f"/repos/{repo}/commits/{source}")
        return ops.text(ops.obj(answer.data).get("sha"), ops.SHA_RE)
    found = await gitdata.tip(client, repo, source)
    if found is None:
        raise GitHubError("not_found", status=404)
    return found


async def _head(client: GitHubClient, repo: str, branch: str) -> str | None:
    try:
        return await gitdata.tip(client, repo, branch)
    except GitHubError:
        return None


async def _create(client: GitHubClient, repo: str, branch: str, sha: str, *, log: Callable[[str], None]) -> None:
    """Create `branch` at `sha`: over the Git protocol (`gitsend.move`), else `POST /repos/{r}/git/refs`, whose refusal
    names the reason. A push whose answer was lost has created the branch when it is at `sha` now, or is once GitHub
    refused the request because it exists."""
    moved = await gitsend.move(client, repo, branch, None, sha, log=log)
    if moved or (moved is None and await _head(client, repo, branch) == sha):
        return
    try:
        await client.request("POST", f"/repos/{repo}/git/refs", body={"ref": f"{gitsend.HEADS}{branch}", "sha": sha})
    except GitHubError:
        if moved is None and await _head(client, repo, branch) == sha:
            return
        raise


async def create_branch(ctx: OperationContext, client: GitHubClient) -> dict[str, Any]:
    repo, branch, source = str(ctx.params["repo"]), str(ctx.params["branch"]), str(ctx.params["from"])
    sha = await resolve(client, repo, source)
    target, done = repo, {"branch": branch, "sha": sha}
    routed = ctx.data.get("fork")
    if isinstance(routed, dict):
        target = (await fork.ensure(client, repo, routed))[0]
        done |= fork.notice(repo, target)
        if not SHA_RE.fullmatch(source):
            await fork.sync(client, target, source)
    try:
        if await push.app_widens_new_ref(client, target, sha):  # a company account's App: `workflows` (ADR-681)
            async with ops.widened_client(ctx.context, ctx.operation, ctx.data, "workflows") as wide:
                await _create(wide, target, branch, sha, log=ctx.env.log)
        else:
            await _create(client, target, branch, sha, log=ctx.env.log)
    except GitHubError as error:
        exists = error.kind == "conflict" or (error.kind == "unprocessable" and EXISTS_TEXT in error.message.lower())
        if refused_here(error) or not exists:
            raise
        if ctx.attempt > 1 and await _head(client, target, branch) == sha:
            return done
        raise OperationFailed("branch_exists", message="The branch exists already.") from None
    return done


execute = ops.executor(create_branch)
