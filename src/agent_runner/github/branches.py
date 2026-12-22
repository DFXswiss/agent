"""Executor `github.create_branch` (05-runner.md section 12.1, 03-api.md section 9).

`from` is resolved to a commit: a full SHA (40 or 64 digits, `rules.FULL_SHA_RE`) is used as it is - also 40 digits in a
SHA-256 repository, where they are no full ID and `POST .../git/refs` refuses them; a branch name through
`GET /repos/{r}/git/ref/heads/{from}`; a short SHA through `GET /repos/{r}/commits/{from}` (an unknown name or SHA is
`not_found`). Then `POST /repos/{r}/git/refs {ref: refs/heads/<branch>, sha}`. A branch that exists already (GitHub:
`409`, or `422` "Reference already exists") is `branch_exists` (not retryable) - except on a retry of this operation
when the branch points at exactly the resolved commit: the earlier attempt created it and only its answer was lost.

An identity that may only read the repository creates the branch in its fork (the pre-check's `fork`, HOT-33):
`from` is resolved in the repository, the fork is created when it has none yet (`fork.ensure`), a `from` that names a
branch is brought to the repository's state in the fork first (`fork.sync`, merge-upstream), and the branch is created
in the fork at the repository's commit. The result names the fork (`fork`).

A company account's GitHub App (ADR-681 section 2) creates a branch whose files below `.github/workflows/` differ from
the default branch with a token that holds `workflows: write` (`push.app_widens_new_ref`, `ops.widened_client`).

While the hub orders it (`start_conflicts.ordered`, the switch `conflict_free_start`, ADR-2039), the resolved commit
must merge into the current head of the repository's working branch (`develop`, else the default branch) without
conflicts before anything is written: a starting point that is that head passes at once, any other one is merged with it
(`start_conflicts.conflicting_paths`) and refused with `head_conflicts_with_base` when files conflict, or
`mergeability_unknown` when that cannot be told. The commit is resolved in the repository also for a fork, so the merge
is read there. The operation does not know the base the branch's pull request will target (ADR-2039 section 3): the
refusal's way out is the working branch's current head for a pull request into the working branch, and a person
(`human.question`) for one into another base.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from agent_runner.github import fork, ops, push, start_conflicts
from agent_runner.github.client import GitHubClient, GitHubError, refused_here
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.operations.rules import FULL_SHA_RE, SHA_RE

EXISTS_TEXT = "reference already exists"


def ref_path(branch: str) -> str:
    return quote(branch, safe="/")


async def resolve(client: GitHubClient, repo: str, source: str) -> str:
    """The commit SHA of a branch name or (short) SHA."""
    if FULL_SHA_RE.fullmatch(source):
        return source
    if SHA_RE.fullmatch(source):
        answer = await client.request("GET", f"/repos/{repo}/commits/{source}")
        return ops.text(ops.obj(answer.data).get("sha"), ops.SHA_RE)
    answer = await client.request("GET", f"/repos/{repo}/git/ref/heads/{ref_path(source)}")
    return ops.text(ops.obj(ops.obj(answer.data).get("object")).get("sha"), ops.SHA_RE)


async def _head(client: GitHubClient, repo: str, branch: str) -> str | None:
    try:
        return await resolve(client, repo, branch)
    except GitHubError:
        return None


async def _clean_start(ctx: OperationContext, client: GitHubClient, sha: str, names: tuple[str, ...]) -> None:
    """The starting point `from` (the commit `sha`) merges into the head of the working branch - the first of the
    order's `names` that exists - without conflicts (`start_conflicts`, ADR-2039); `head_conflicts_with_base`
    otherwise. A starting point that is that head passes without a further read."""
    repo, branch, source = str(ctx.params["repo"]), str(ctx.params["branch"]), str(ctx.params["from"])
    async with start_conflicts.reading(source, "the working branch"):  # unanswered: `mergeability_unknown`
        working, head = await start_conflicts.working_branch(client, repo, names)
    if sha == head:
        return
    start = start_conflicts.Start(repo, working, head, sha, source, repo, sha, for_branch=True)
    paths = await start_conflicts.conflicting_paths(ctx, client, start)
    if paths:
        raise start_conflicts.branch_refused(start, branch, paths)


async def _target(client: GitHubClient, repo: str, routed: object) -> str | None:
    """Where an earlier attempt created the branch: the repository itself, the fork the pre-check named, or - when the
    pre-check found no fork and the write would create it (`create`) - the identity's fork as it is now, looked up read
    only (`fork.find`, no write); None while that fork does not exist or cannot be looked up."""
    if not isinstance(routed, dict):
        return repo
    if not routed.get("create"):
        return str(routed["repo"])
    try:
        found = await fork.find(client, repo, str(routed["owner"]))
    except (fork.Unreachable, fork.LookupFailed):
        return None
    if found is None:
        return None
    return ops.text(found.get("full_name"), ops.REPO_RE)


async def _made(client: GitHubClient, repo: str, branch: str, sha: str, routed: object) -> dict[str, Any] | None:
    """The result of a repeated attempt whose branch exists already at the resolved commit `sha` (`_target`), as the
    lost answer of an earlier attempt would have named it; None otherwise. Read before the conflict check, so a check
    of an earlier attempt's branch never refuses it."""
    target = await _target(client, repo, routed)
    if target is None:
        return None
    if await _head(client, target, branch) != sha:
        return None
    done: dict[str, Any] = {"branch": branch, "sha": sha}
    if target != repo:
        done["fork"] = target
    return done


async def create_branch(ctx: OperationContext, client: GitHubClient) -> dict[str, Any]:
    repo, branch, source = str(ctx.params["repo"]), str(ctx.params["branch"]), str(ctx.params["from"])
    names = start_conflicts.order()  # read once: a device state that arrives meanwhile changes nothing for this attempt
    sha = await resolve(client, repo, source)
    if names is not None:  # the hub's switch `conflict_free_start` (ADR-2039)
        if ctx.attempt > 1:  # a lost answer: attempt 1 created it, and no check may say nothing was created
            made = await _made(client, repo, branch, sha, ctx.data.get("fork"))
            if made is not None:
                return made
        await _clean_start(ctx, client, sha, names)
    target, done = repo, {"branch": branch, "sha": sha}
    routed = ctx.data.get("fork")
    if isinstance(routed, dict):
        target = done["fork"] = (await fork.ensure(client, repo, routed))[0]
        if not SHA_RE.fullmatch(source):
            await fork.sync(client, target, source)
    body = {"ref": f"refs/heads/{branch}", "sha": sha}
    try:
        if await push.app_widens_new_ref(client, target, sha):  # a company account's App: `workflows` (ADR-681)
            async with ops.widened_client(ctx.context, ctx.operation, ctx.data, "workflows") as wide:
                await wide.request("POST", f"/repos/{target}/git/refs", body=body)
        else:
            await client.request("POST", f"/repos/{target}/git/refs", body=body)
    except GitHubError as error:
        exists = error.kind == "conflict" or (error.kind == "unprocessable" and EXISTS_TEXT in error.message.lower())
        if refused_here(error) or not exists:
            raise
        if ctx.attempt > 1 and await _head(client, target, branch) == sha:
            return done
        raise OperationFailed("branch_exists", message="The branch exists already.") from None
    return done


execute = ops.executor(create_branch)
