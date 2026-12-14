"""GitHub access inside the pre-checks of `github.checkout`, `github.commit` and `github.push` (03-api.md section 9
"Repository-level checks"; the same codes as `precheck.repo_access` of RUN-09).

`client(request)` opens the client of the identity the pre-check resolved (`identity.current`, KOR-47) and turns
every failure into `CheckFailed`: a missing or refused connection (`NotConnected`, `401`) is `github_not_connected`,
a `403` of any request in the block what the repository check would answer for it (`reach.forbidden`: the next step
of an access refusal, the missing permission of a company account's App), any other GitHub failure `upstream_error`
(a pre-check is not retried; the session may request the operation again; an organisation that requires SSO
authorisation of the token is named, `ops.SSO_REQUIRED`). That general sentence names neither the request nor GitHub's
answer, so a pre-check may name them itself before the block sees the failure: the pre-check of `github.merge_base`
does for its four requests (`merge_base.request_failed`, as HOT-56 rule 3), and leaves the `403`s `reach.forbidden`
names, `401`, SSO and `rate_limited` to this block. `repository(client,
repo)` is `GET /repos/{repo}` with an access refusal -> `repo_not_accessible` with the one next step
(`reach.refusal`, KOR-65) and returns the answer (default branch, `html_url`), so the pre-checks need no second
request for it. `writable(client, repo)` adds where a write goes: the repository itself, or the fork of an identity
that may only read it (`fork.route`, HOT-33).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from agent_runner.github import fork, identity, ops, reach
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.github.precheck import ACCESS_FAILED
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
        refused = reach.forbidden(opened, request.params.get("repo"), error)
        if refused is not None:
            raise refused from None
        if error.kind == "unauthorized":
            raise CheckFailed("github_not_connected", message=ops.NOT_CONNECTED) from None
        raise CheckFailed("upstream_error", message=ops.SSO_REQUIRED if error.sso else ACCESS_FAILED) from None


async def repository(github: GitHubClient, repo: str, *, write: bool = False) -> dict[str, Any]:
    """The repository answer; with `write` the write must be possible, directly or through the identity's fork
    (`fork.route`: `repo_read_only` when neither is)."""
    try:
        answer = await github.request("GET", f"/repos/{repo}")
    except GitHubError as error:
        refused = reach.refusal(github, repo, error)
        if refused is not None:
            raise refused from None
        raise
    found = ops.obj(answer.data)
    if write:
        await fork.route(github, repo, found)
    return found


async def writable(github: GitHubClient, repo: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """The repository answer and where a write goes: None for the repository itself, else the fork's data
    (`fork.route`, HOT-33)."""
    found = await repository(github, repo)
    return found, await fork.route(github, repo, found)
