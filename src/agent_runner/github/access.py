"""GitHub access inside the pre-checks of `github.checkout`, `github.commit` and `github.push` (03-api.md section 9
"Repository-level checks"; the same codes as `precheck.repo_access` of RUN-09).

`client(request)` opens the client of the identity the pre-check resolved (`identity.current`, KOR-47) and turns
every failure into `CheckFailed`: a missing or refused connection (`NotConnected`, `401`) is `github_not_connected`,
a `403` of any request in the block what the repository check would answer for it (`reach.forbidden`: the next step
of an access refusal, the missing permission of a company account's App), a repository GitHub redirects
`repo_not_accessible` with the request to use its current name (`reach.renamed`), any other failure `upstream_error`
(an organisation that requires SSO authorisation of the token is named, `ops.SSO_REQUIRED`; a failure of the moment,
`GitHubError.retryable` - GitHub unreachable, a server error, or the hub that could not hand the identity's token -
also marks the step's note transient, so the pipeline holds the operation as `github_unavailable` and checks it again,
HOT-52, `precheck.access_failed`; only a lasting failure is refused, and the session may request it again). That
general sentence names neither the request nor GitHub's answer, so a pre-check may name them itself before the block
sees the failure: the pre-check of `github.merge_base` does for its four requests (`merge_base.request_failed`, as
HOT-56 rule 3), and leaves the `403`s `reach.forbidden` names, `401`, SSO and `rate_limited` to this block.
`repository(client, repo)` is `GET /repos/{repo}` with an access refusal -> `repo_not_accessible` with the one next step
(`reach.refusal`, KOR-65) and returns the answer (default branch, `html_url`), so the pre-checks need no second
request for it. `writable(client, repo)` adds where a write goes: the repository itself, or the fork of an identity
that may only read it (`fork.route`, HOT-33).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from agent_runner.github import fork, identity, ops, reach
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.github.precheck import access_failed
from agent_runner.operations.extensions import CheckFailed, PrecheckRequest


@asynccontextmanager
async def client(request: PrecheckRequest) -> AsyncIterator[GitHubClient]:
    opened: GitHubClient | None = None
    try:
        async with ops.identity_client(request.context, request.operation, identity.current().data()) as opened:
            yield opened
    except ops.NotConnected:
        raise CheckFailed("github_not_connected", message=ops.NOT_CONNECTED) from None
    except GitHubError as error:
        # a `403` of a later read (`GET /pulls/{n}` of `github.merge_base`): the same cause and next step as the
        # repository check, never the general sentence
        refused = reach.renamed(error) or reach.forbidden(opened, request.params.get("repo"), error)
        if refused is not None:
            try:
                raise refused from None
            finally:  # no cycle with its traceback (`GitHubClient._ask`)
                del refused
        if error.kind == "unauthorized":
            raise CheckFailed("github_not_connected", message=ops.NOT_CONNECTED) from None
        if error.sso:
            raise CheckFailed("upstream_error", message=ops.SSO_REQUIRED) from None
        raise access_failed(error) from None


async def repository(github: GitHubClient, repo: str, *, write: bool = False) -> dict[str, Any]:
    """The repository answer; with `write` the write must be possible, directly or through the identity's fork
    (`fork.route`: `repo_read_only` when neither is). Its `id` is marked where the response cache gave it
    (`ops.confirmed`)."""
    try:
        answer = await github.request("GET", f"/repos/{repo}")
    except GitHubError as error:
        refused = reach.refusal(github, repo, error)
        if refused is not None:
            try:
                raise refused from None
            finally:
                del refused
        raise
    found = ops.confirmed(answer)
    if write:
        await fork.route(github, repo, found)
    return found


async def writable(
    github: GitHubClient, repo: str, *, first: Callable[[dict[str, Any]], Awaitable[None]] | None = None
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """The repository answer and where a write goes: None for the repository itself, else the fork's data
    (`fork.route`, HOT-33). `first` judges the repository answer before the way through a fork is looked for: a write
    that belongs in the repository itself needs no fork, so a missing one never refuses it."""
    found = await repository(github, repo)
    if first is not None:
        await first(found)
    return found, await fork.route(github, repo, found)
