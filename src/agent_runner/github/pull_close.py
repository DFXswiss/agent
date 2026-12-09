"""`github.close_pull_request` (ADR-841; 05-runner.md section 12.1, 03-api.md section 9): a session closes a pull
request it replaced, optionally with a one-line comment that names the successor.

The type of its own, and not `state` on `github.update_pull_request`: that type sets values without a bound of who
opened the pull request (HOT-30 #3) and deliberately has no field that closes (HOT-30 #1); closing is a one-way change
of state with bounds of its own (below). The type has no field that reopens, merges, approves or deletes a branch.

Pre-check `close_check` (after the identity resolution, `identity.resolved`):

1. `comment` names no vendor or model of AI (`text_gate.vendor_free`, ADR-657) and keeps the comment rules (ADR-382):
   no review or report shape (`text_rules.shape`) and the team rule, one English sentence (`text_rules.summary`); a
   refusal is `params_invalid` with the pointer `/params/comment`. The contract keeps it to one line.
2. `GET /repos/{r}` (access, `access.repository`: `repo_not_accessible` with its next step) and the pull request (`GET
   /pulls/{n}`; `404` -> `not_found`).
3. A merged pull request is `rights_denied` (`MERGED`), one that is not open `rights_denied` (`NOT_OPEN`): the type
   never reopens a pull request, so also not one closed for public-repository hygiene.
4. The pull request was opened by the acting GitHub account: its `user.id` is the account's (`account_id`: the App's
   bot user of a company account, `client.bot_id`, else `GET /user`). Another account's pull request needs, first, an
   account that may close it - the repository answer's `permissions` name triage or higher (`may_close`; a company
   account's App, whose installation writes pull requests, has none to read) - else `rights_denied` (`NOT_PERMITTED`),
   so no comment is posted for a close GitHub would refuse; and then `quote`: the words of the person's verified
   instruction of this turn that ask for it and name the pull request (a bare `#<number>`, or `owner/name#<number>` or
   its address of this repository, `names`), checked like the quote of `task.mode` (ADR-098 section 3,
   `modes.quote.instructed`: a main session, the acting person's newest accepted prompt). Without a quote
   `rights_denied` (`NOT_OWN`), with one that does not name the pull request `rights_denied` (`NOT_NAMED`), with one
   that is not part of that instruction `rights_denied` (`NOT_INSTRUCTED`).

Executor `close_pull_request`: the pull request is read again. A merged one is `rights_denied` (`MERGED`). An open one
gets the comment first, unless a comment of the acting account with exactly that text is already on it (an earlier
attempt whose answer was lost posted it), then `PATCH /pulls/{n} {"state": "closed"}` - nothing else: no head ref, no
branch, no merge. A pull request that is already closed (an earlier attempt, or a person, closed it after the
pre-check) is left as it is and gets no comment. Result `{number, url, state, comment_url?}` after the change
(`comment_url`: the comment this operation posted or found).
"""

from __future__ import annotations

import re
from typing import Any, cast

from agent_runner.github import access, ops, text_gate, text_rules
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.modes import quote
from agent_runner.operations.extensions import (
    CheckFailed,
    OperationContext,
    OperationFailed,
    PrecheckRequest,
    PrecheckResult,
)
from agent_runner.orgs.db import session as store_session
from agent_runner.sync.runtime import SyncRuntime, runtime

POINTER = "/params/comment"
NO_PULL = "The pull request does not exist in the repository."
MERGED = "The pull request is merged; github.close_pull_request never closes a merged pull request."
NOT_OPEN = (
    "The pull request is not open: github.close_pull_request closes only an open pull request and never reopens one."
)
NOT_OWN = (
    "Another account opened the pull request: github.close_pull_request closes a pull request the acting GitHub account"
    " opened, or another one only with quote, the words of the person's instruction of this turn that ask to close it."
)
NOT_NAMED = (
    "The quote does not name the pull request: quote the words of the person's instruction that name it as #<number>"
    " or by its address."
)
NOT_PERMITTED = (
    "The acting GitHub account may not close a pull request another account opened in this repository: that needs the"
    " role triage or higher."
)
CLOSERS = ("triage", "push", "maintain", "admin")
"""The repository permissions that may close another account's pull request (GitHub's roles triage and higher)."""
REPO_PART = r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"
BARE = r"(?<![A-Za-z0-9_./-])"
"""A `#` that does not follow a name: a bare reference to the repository's own pull request."""
NOT_INSTRUCTED = (
    "The quote is not part of the person's instruction of this turn; only a person's instruction lets a session close a"
    " pull request another account opened - ask with human.question."
)


def judge(comment: str) -> None:
    """Refuse a comment that breaks the comment rules (module docstring, pre-check step 1)."""
    broken = text_rules.shape(comment, a38_review=False) or text_rules.summary(comment, text_rules.TEAM)
    if broken:
        raise text_gate.refused(broken, POINTER)


async def account_id(github: GitHubClient) -> int:
    """The account the client acts as: the bot user of a company account's App (`client.bot_id`, ADR-681 section 5: an
    installation token has no `GET /user`), else `GET /user`."""
    if github.bot_id is not None:
        return github.bot_id
    answer = await github.request("GET", "/user")
    return ops.integer(ops.obj(answer.data).get("id"))


def opener(pull: dict[str, Any]) -> int | None:
    """The account ID of the pull request's author, None when GitHub names none (a deleted account is `ghost`)."""
    user = pull.get("user")
    found = user.get("id") if isinstance(user, dict) else None
    return found if type(found) is int else None


def names(text: str, number: int, repo: str) -> bool:
    """Whether `text` names pull request `number` of `repo`: a bare `#<number>`, or `owner/name#<number>` or an
    address `/owner/name/pull/<number>` whose `owner/name` is `repo` (any case); never followed by another digit. A
    reference to the same number in another repository does not count."""
    pattern = rf"(?:(?P<qualified>{REPO_PART})#|{BARE}#|/(?P<address>{REPO_PART})/pull/){number}(?![0-9])"
    for match in re.finditer(pattern, text):
        named = match.group("qualified") or match.group("address")
        if named is None or named.lower() == repo.lower():
            return True
    return False


def may_close(answer: dict[str, Any]) -> bool:
    """Whether the repository answer gives the account a role that closes another account's pull request
    (`CLOSERS`); an answer without `permissions` gives none."""
    permissions = answer.get("permissions")
    return isinstance(permissions, dict) and any(permissions.get(name) is True for name in CLOSERS)


async def instructed(request: PrecheckRequest) -> bool:
    """Whether `quote` is part of the acting person's verified instruction of this turn (`quote.instructed`)."""
    storage_key = cast(SyncRuntime, runtime(request.context)).storage_key
    async with store_session(request.context.pool) as conn:
        return await quote.instructed(
            conn, storage_key, request.session, request.operation.actor_id, str(request.params["quote"])
        )


async def close_check(request: PrecheckRequest) -> PrecheckResult:
    params = request.params
    text_gate.vendor_free(request)
    if "comment" in params:
        judge(str(params["comment"]))
    repo, number = str(params["repo"]), int(params["number"])
    async with access.client(request) as github:
        found = await access.repository(github, repo)
        try:
            answer = await github.request("GET", f"/repos/{repo}/pulls/{number}")
        except GitHubError as error:
            if error.kind == "not_found":
                raise CheckFailed("not_found", message=NO_PULL) from None
            raise
        pull = ops.obj(answer.data)
        if pull.get("merged") is True:
            raise CheckFailed("rights_denied", message=MERGED)
        if pull.get("state") != "open":
            raise CheckFailed("rights_denied", message=NOT_OPEN)
        own = opener(pull) == await account_id(github)
        app = github.bot_id is not None
    if not own:
        if not app and not may_close(found):
            raise CheckFailed("rights_denied", message=NOT_PERMITTED)
        if "quote" not in params:
            raise CheckFailed("rights_denied", message=NOT_OWN)
        if not names(str(params["quote"]), number, repo):
            raise CheckFailed("rights_denied", message=NOT_NAMED)
        if not await instructed(request):
            raise CheckFailed("rights_denied", message=NOT_INSTRUCTED)
    return PrecheckResult()


async def posted(github: GitHubClient, repo: str, number: int, comment: str) -> str | None:
    """The address of a comment of the acting account on the pull request with exactly `comment`, None without one."""
    account = await account_id(github)
    for item in await github.items(f"/repos/{repo}/issues/{number}/comments"):
        found = ops.obj(item)
        if found.get("body") == comment and opener(found) == account:
            return ops.text(found.get("html_url"), ops.URL_RE)
    return None


async def close_pull_request(ctx: OperationContext, github: GitHubClient) -> dict[str, Any]:
    params = ctx.params
    repo, number = str(params["repo"]), int(params["number"])
    path = f"/repos/{repo}/pulls/{number}"
    pull = ops.obj((await github.request("GET", path)).data)
    if pull.get("merged") is True:
        raise OperationFailed("rights_denied", message=MERGED)
    comment_url: str | None = None
    if pull.get("state") == "open":
        if "comment" in params:
            comment = str(params["comment"])
            comment_url = await posted(github, repo, number, comment)
            if comment_url is None:
                sent = await github.request("POST", f"/repos/{repo}/issues/{number}/comments", body={"body": comment})
                comment_url = ops.text(ops.obj(sent.data).get("html_url"), ops.URL_RE)
        pull = ops.obj((await github.request("PATCH", path, body={"state": "closed"})).data)
    state = pull.get("state")
    if state not in ("open", "closed"):
        raise ops.invalid()
    result: dict[str, Any] = {
        "number": ops.integer(pull.get("number"), ops.MAX_NUMBER),
        "url": ops.text(pull.get("html_url"), ops.URL_RE),
        "state": state,
    }
    if comment_url is not None:
        result["comment_url"] = comment_url
    return result


execute = ops.executor(close_pull_request)
