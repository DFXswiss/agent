"""Executors `github.create_branch` and `github.delete_branch` (05-runner.md section 12.1, 03-api.md section 9).

**`github.create_branch`**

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

**`github.delete_branch`**

It deletes `branch` of `repo` only while its head is `expected_sha`, and its result names that commit, so
`github.create_branch` with `from` that commit makes the branch again.

1. The branch's head is read (`gitdata.tip`): no such branch is `not_found` ("The branch does not exist."), another
   head `non_fast_forward` with the reason `head_changed` and the head found; nothing is deleted then.
2. The open pull requests of the repository whose head is the branch, and those whose base it is, are read (`GET
   /repos/{r}/pulls?state=open&head={owner}:{branch}` and `...&base={branch}`, one page of 100 each) for the result:
   what becomes of them with the branch is GitHub's, and no rule of the platform is added to that. The pull requests
   another repository has open from the branch, the upstream of a fork, stay unnamed.
3. The branch is deleted with a push of the ref alone from `expected_sha` to nothing (`gitsend.remove`): GitHub
   compares the old commit with the branch under its lock, so a branch that moved between the read and the deletion
   stays.

**A branch is never deleted without a comparison of its head made at GitHub itself**: that push is the only request
that deletes, and its failure ends the operation.

- GitHub's offer names another head, or none: `head_changed` with that head, or `not_found`; no command was sent.
- GitHub refuses the command: the head is read once more only to name the outcome - another head is `head_changed`, no
  branch `not_found`, and a branch still at `expected_sha` ends the operation as `upstream_error`, not retryable, with
  GitHub's own reason unchanged (`REFUSED_PUSH`; a protected branch, the default branch, a rule of the repository).
- GitHub refuses the request of the push with an HTTP status (a right the token lacks): `upstream_error`, not
  retryable, with GitHub's request, status and message (`ops.refused_text`).
- No answer to the command: the head is read; a branch that is gone was deleted by that push (success), another head is
  `head_changed`, and a branch still at `expected_sha` is `upstream_error` with `retryable`. While that outcome is
  open - the read failed, or the branch was still there - the operation is remembered (`_sent`): a later attempt of it
  that finds no branch ends as deleted, with the pull requests read before, and never as `not_found`.
- No offer, GitHub not reachable, a `429` or a `5xx`: `upstream_error` with `retryable`, never a refusal.

The platform adds no refusal of its own and rewrites none. The branch is deleted in the repository the operation
names: no fork is looked for, a fork's branch is deleted by naming the fork.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.github import fork, gitdata, gitsend, gitwire, ops, push
from agent_runner.github.client import GitHubClient, GitHubError, refused_here
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.operations.rules import FULL_SHA_RE, SHA_RE

EXISTS_TEXT = "reference already exists"
MISSING_TEXT = "The branch does not exist."
HEAD_CHANGED = "head_changed"
"""The reason a `github.delete_branch` names when the branch is not at the expected commit."""
REFUSED_PUSH = "GitHub refused the deletion of the branch: "
"""What precedes GitHub's own reason of a refused deletion, which follows unchanged."""
UNANSWERED = "GitHub did not answer the deletion of the branch; the branch is still there."
PULLS_MAX = 100
"""The most open pull requests of a deleted branch its result names."""
SENT_MAX = 256
_sent: dict[str, list[int]] = {}
"""The operations whose deletion went out and got no answer while its outcome is still open, each with the pull
requests it read before: operation ID -> numbers, the newest `SENT_MAX`, in this daemon's memory. A later attempt of
such an operation that finds no branch ends as deleted (`delete_branch`)."""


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


def _at(head: str | None, expected: str) -> None:
    """The branch is at `expected`: a missing branch is `not_found`, one at another commit `non_fast_forward` with the
    reason `head_changed` and the head found."""
    if head is None:
        raise OperationFailed("not_found", message=MISSING_TEXT)
    if head.lower() != expected:
        text = f"{HEAD_CHANGED}: the branch is at {head.lower()}, not at expected_sha; nothing was deleted."
        raise OperationFailed("non_fast_forward", message=text)


async def _open_from(client: GitHubClient, repo: str, branch: str) -> list[int]:
    """The numbers of the repository's open pull requests whose head is `branch` of the repository itself, and of
    those whose base it is: the first `PULLS_MAX` of each (one page of `GET /repos/{r}/pulls` each), at most
    `PULLS_MAX` together. The pull requests another repository has open from the branch - the upstream of a fork -
    are not read and stay unnamed."""
    found: set[int] = set()
    for named in ({"head": f"{repo.split('/', 1)[0]}:{branch}"}, {"base": branch}):
        query: dict[str, str | int] = {"state": "open", **named, "per_page": PULLS_MAX}
        answer = await client.request("GET", f"/repos/{repo}/pulls", params=query)
        if not isinstance(answer.data, list):
            raise ops.invalid()
        found |= {ops.integer(ops.obj(item).get("number"), ops.MAX_NUMBER) for item in answer.data}
    return sorted(found)[:PULLS_MAX]


def _note(key: str, pulls: list[int]) -> None:
    """Remember that the deletion of the operation `key` went out without an answer (`_sent`)."""
    _sent.pop(key, None)
    while len(_sent) >= SENT_MAX:
        del _sent[next(iter(_sent))]
    _sent[key] = pulls


async def _removed(ctx: OperationContext, client: GitHubClient, pulls: list[int]) -> None:
    """Delete the branch with the one push that compares its head at GitHub (`gitsend.remove`), and end the operation
    with what came of it when the push did not delete (module docstring). It returns only when the branch is gone by
    that push. `pulls` are the pull requests read before, kept for a later attempt while the outcome is open."""
    repo, branch = str(ctx.params["repo"]), str(ctx.params["branch"])
    expected = str(ctx.params["expected_sha"]).lower()
    key = str(ctx.operation.id)
    try:
        await gitsend.remove(client, repo, branch, expected)
    except gitsend.Elsewhere as found:
        _at(found.head, expected)
        raise OperationFailed("upstream_error", retryable=True, message=UNANSWERED) from None
    except gitsend.Refused as refused:
        ctx.env.log(f"runner.github git_push_refused reason={refused.reason.replace(branch, 'the branch')}")
        _at(await gitdata.tip(client, repo, branch), expected)
        raise OperationFailed("upstream_error", message=ops.printable_cut(REFUSED_PUSH + refused.reason)) from None
    except gitsend.Unanswered as lost:
        ctx.env.log(f"runner.github git_push_unanswered error={lost}")
        _note(key, pulls)  # kept while the outcome is open: a read that fails here leaves it to the next attempt
        head = await gitdata.tip(client, repo, branch)
        if head is None:  # the push arrived and only its answer was lost
            return
        if head.lower() != expected:
            _sent.pop(key, None)
        _at(head, expected)
        raise OperationFailed("upstream_error", retryable=True, message=UNANSWERED) from None
    except gitwire.WireInvalid as error:
        ctx.env.log(f"runner.github git_push_failed sent=False error={error}")
        raise OperationFailed("upstream_error", retryable=True, message=UNANSWERED) from None
    except GitHubError as error:
        if refused_here(error) or error.retryable or error.status is None or error.sso or error.kind == "unauthorized":
            raise
        ctx.context.log.write(ops.refused_line(ctx, error))
        raise OperationFailed("upstream_error", message=ops.refused_text(error)) from None


async def delete_branch(ctx: OperationContext, client: GitHubClient) -> dict[str, Any]:
    """`github.delete_branch` (module docstring)."""
    repo, branch = str(ctx.params["repo"]), str(ctx.params["branch"])
    expected = str(ctx.params["expected_sha"]).lower()
    key = str(ctx.operation.id)
    head = await gitdata.tip(client, repo, branch)
    if head is None and key in _sent:  # an earlier attempt's deletion took effect; only its outcome stayed open
        return {"branch": branch, "sha": expected, "pull_requests": _sent.pop(key)}
    _at(head, expected)
    pulls = await _open_from(client, repo, branch)
    await _removed(ctx, client, pulls)
    _sent.pop(key, None)
    return {"branch": branch, "sha": expected, "pull_requests": pulls}


execute_delete = ops.executor(delete_branch)
