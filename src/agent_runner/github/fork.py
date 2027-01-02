"""Writing through the fork of the acting identity when it may only read the repository (HOT-33).

GitHub answers `permissions` with every `GET /repos/{repo}`. An identity with the role `read` or `triage` reads the
repository (`pull` true) but may not push (`push` false); the usual way to contribute is then the identity's own fork
and a pull request from it. The write types (`reach.PUSH_TYPES`: `github.create_branch`, `github.commit`,
`github.push`) and `github.create_pull_request` take that way by themselves, so a session names the repository it works
on and never the fork:

- `route(client, repo, answer)` (pre-check of the write types): `permissions.push` not false -> None, the write goes to
  the repository as before (`reach.check_write` still checks a GitHub App token's installation). Otherwise the fork of
  the identity (`find`), decided by the fork relation, never by the name (HOT-56): `GET /repos/{login}/{name}` is only
  a shortcut, taken when it answers a fork whose `parent` is the repository; any other answer of it that is no
  transient failure - `404`, a redirect (GitHub answers the old name of a renamed repository with `301`), a refusal or
  a repository that is no fork of it - leads to the repository's fork list (`GET /repos/{repo}/forks`) and the fork
  owned by the identity there, whatever its name. A fork found -> `{repo: <fork>, owner, create: false}`; one the
  identity may not push to either -> `repo_read_only`. No fork and the repository does not allow forks
  (`allow_forking` false: the organisation's or the repository's setting) -> `repo_read_only`. No fork, forks allowed
  -> `{repo: null, owner, create: true}`: the executor creates it (`ensure`), so nothing is written before the hub
  registered the operation.
- Failures of the search for the fork (HOT-56) name the cause and the next step instead of the pre-check's general
  sentence: the fork list names a fork the connection cannot read -> `repo_read_only` naming that fork
  (`fork_unreachable`); GitHub answering the search otherwise than expected -> `upstream_error` naming the request
  and GitHub's status (`lookup_failed`). Transient failures (network, `5xx`, rate limits: the pipeline holds those
  for GitHub's quota, HOT-52), `401` and an organisation's SSO requirement pass on as before.
- `ensure(client, repo, routed)` (executors): the fork's full name and web URL; with `create` `POST
  /repos/{repo}/forks` (GitHub answers an existing fork of the account as well, so a repeated attempt finds the first
  one) and a wait for its default branch (GitHub creates a fork asynchronously): `READY_DELAYS`, then a retryable
  `upstream_error`. GitHub refusing the fork (`403`, `404`, `422`) is `repo_read_only`.
- `sync(client, fork, branch)` (`github.create_branch`, before the branch is created): `POST
  /repos/{fork}/merge-upstream {branch}` brings the fork's base branch to the repository's state. A branch missing in
  the fork or diverged from the repository (`404`, `409`, `422`) is left as it is: the new branch starts at the
  repository's commit anyway (forks share their objects with the repository).
- `pull_route(client, repo, answer, head)` (`github.create_pull_request`): where the hub says that the head lives in the
  fork (`branch_home.FORK`), the pull request is opened from there (`head` = `<fork owner>:<head>`). The fork is
  found as for `route`, with the same messages. An account without a fork, or a fork without the head, is `not_found`
  and says so: the repository is never taken in its place, where a branch of the same name could be another one
  (Review 2 of #5252).

`repo_read_only` is never held (`operations.pipeline` holds only `github_not_connected` and `repo_not_accessible`):
nothing the platform waits for would change it, so the session and the person get the exact sentence at once. Every
result of a write through a fork names it (`fork`), so the session knows where its branch is. The results of
`github.create_branch` and `github.create_pull_request` also say what will not run for it and what helps
(`fork_notice`, `notice`).

The way through a fork is the last one (HOT-33 addendum of 2026-12-31): `branch_home.writes_here` runs before `route`
and `pull_route`, and the repository itself is taken while the hub names an account of the task that writes it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

from agent_runner.github import gitdata, ops, reach
from agent_runner.github.client import GitHubClient, GitHubError, refused_here
from agent_runner.operations.extensions import CheckFailed, OperationFailed

READY_DELAYS = (1.0, 2.0, 4.0, 8.0)
"""Seconds between the reads of a new fork's default branch (GitHub creates a fork asynchronously)."""
RIGHTS = ("admin", "maintain", "push", "triage", "pull")
REFUSED = frozenset({"forbidden", "not_found", "unprocessable"})
"""GitHub's answers to a fork that cannot be created for the account."""
KEEP = frozenset({"not_found", "conflict", "unprocessable"})
"""GitHub's answers to a merge-upstream that leaves the fork's branch as it is (missing or diverged)."""

MESSAGES = {
    "no_forks": (
        "The GitHub account {login} may only read {repo} (its rights there: {rights}), has no fork of it, and {repo}"
        " does not allow forks, so the platform can write neither to it nor through a fork. Next step for the owner"
        " of the task's GitHub identity: ask an owner of {repo} to give {login} write access or to allow forks"
        " ({url}), then request the operation again."
    ),
    "fork_refused": (
        "The GitHub account {login} may only read {repo} (its rights there: {rights}), and GitHub refused to create a"
        " fork of it for {login}. Next step for the owner of the task's GitHub identity: ask an owner of {repo} to"
        " give {login} write access or to allow forks ({url}), then request the operation again."
    ),
    "fork_read_only": (
        "The GitHub account {login} may only read {repo} (its rights there: {rights}), and the connection may not write"
        " its fork {fork} either. Next step for the owner of the task's GitHub identity: give the GitHub connection"
        " write access to {fork}, or ask an owner of {repo} to give {login} write access ({url}), then request the"
        " operation again."
    ),
    "fork_unreachable": (
        "The GitHub account {login} may only read {repo} (its rights there: {rights}), so the platform writes through"
        " its fork {fork}, and the GitHub connection cannot read that fork (GitHub's answer: {status}). Next step for"
        " the owner of the task's GitHub identity: give the GitHub connection access to {fork} ({fork_url}), then"
        " request the operation again."
    ),
    "head_here": (
        "The GitHub account {login} may only read {repo} (its rights there: {rights}), and the head branch of pull"
        " request #{number} is in {repo} itself: the merge commit would go to a fork of {login} and never reach the"
        " pull request."
    ),
    "merge_here": (
        "The GitHub account {login} may only read {repo} (its rights there: {rights}), and the merge commit {commit}"
        " was made in {repo} itself: its push would go to a fork of {login} and never reach the pull request."
    ),
    "branch_here": (
        "The GitHub account that acts here may only read {repo} (its rights there: {rights}): the branch would go to"
        " its fork, and the platform starts no light checks for a pull request from a fork, so it could never be"
        " finished."
    ),
    "author_here": (
        "The GitHub account that acts here may only read {repo} (its rights there: {rights}), and {author} opened pull"
        " request #{number}: GitHub lets only its author or an account that may write {repo} change it."
    ),
    "head_missing": (
        "The head of this pull request belongs in the fork of {login}, because the GitHub account may only read {repo}"
        " (its rights there: {rights}), and {missing}; nothing was written. Next step: push the branch with"
        " github.push, then request the operation again. For a branch that is in {repo} itself, name a GitHub App that"
        " writes {repo} in the parameter github_identity."
    ),
    "lookup_failed": (
        "The GitHub account {login} may only read {repo} (its rights there: {rights}), so the platform writes through"
        " its fork, and the search for that fork failed (GitHub's answer to {request}: {status}). Next step: request"
        " the operation again; if it fails the same way, the owner of the task's GitHub identity checks the forks of"
        " {repo} ({url}/forks) and reports this message to the maintainers of the platform."
    ),
}
NOT_READY = "GitHub has not finished creating the fork yet."
NOTICE = (
    "This branch is in the fork {fork}, not in {repo}. The platform starts no light checks for a pull request from a"
    " fork, so its heavy runs stay refused and the hub does not merge it. What helps: an admin of the organization"
    " enables a company GitHub account (a GitHub App) that may write the repository for this workgroup, or an owner of"
    " the repository gives the acting GitHub account write access; then make the branch again with"
    " github.create_branch, take the change over and open the pull request from it. Say this in your answer now; do"
    " not wait for the checks."
)
"""At most 1024 characters with the longest names of a repository (`ops/objects.json#/$defs/fork_notice`)."""


def notice(repo: str, fork: str) -> dict[str, str]:
    """The fields of a result whose branch is in a fork: the fork and, in words, what will not run for it and what
    helps (HOT-33 addendum of 2026-12-31), so the session never waits for checks that nothing starts."""
    return {"fork": fork, "fork_notice": NOTICE.format(repo=repo, fork=fork)}


def rights(answer: Mapping[str, Any]) -> str:
    """The rights `permissions` grants, in GitHub's order (`pull, triage` for the role triage)."""
    permissions = answer.get("permissions")
    granted = [name for name in RIGHTS if isinstance(permissions, dict) and permissions.get(name) is True]
    return ", ".join(granted) or "none"


def read_only(client: GitHubClient, repo: str, why: str, **values: str) -> str:
    """The fixed sentence of `repo_read_only` (printable ASCII, at most 1024 characters)."""
    text = MESSAGES[why].format(repo=repo, url=f"{client.web_url}/{repo}", **values)
    return text[:1024]


def may_push(answer: Mapping[str, Any]) -> bool:
    """Whether a repository answer leaves the push to GitHub: only an explicit `permissions.push` false is no."""
    permissions = answer.get("permissions")
    return not (isinstance(permissions, dict) and permissions.get("push") is False)


def app_writes_itself(client: GitHubClient) -> bool:
    """The client carries an installation token of a company account's GitHub App (ADR-681): an App has no account
    of its own to fork into and no `GET /user`; it writes the repository its installation reaches, narrowed to the
    operation's permissions (a repository answer's `permissions` say nothing about that), and GitHub refuses what the
    installation may not do."""
    return client.company_app is not None


async def login(client: GitHubClient) -> str:
    """The account of the token (`GET /user`)."""
    answer = await client.request("GET", "/user")
    return ops.text(ops.obj(answer.data).get("login"), ops.LOGIN_RE)


def _forks(found: Mapping[str, Any], repo: str) -> bool:
    parent = found.get("parent")
    named = parent.get("full_name") if isinstance(parent, dict) else None
    return found.get("fork") is True and isinstance(named, str) and named.lower() == repo.lower()


def passes_on(error: GitHubError) -> bool:
    """Whether a failure of the search for the fork stays what it is (module docstring): transient failures, a token
    GitHub no longer knows and an organisation's SSO requirement have their own handling."""
    return error.retryable or error.kind == "unauthorized" or error.sso


class Unreachable(Exception):
    """The fork list names `fork`, and the connection cannot read it (GitHub's answer: `error`)."""

    def __init__(self, fork: str, error: GitHubError) -> None:
        super().__init__(fork)
        self.fork = fork
        self.error = error


class LookupFailed(Exception):
    """GitHub answered a request of the search for the fork otherwise than expected (`request`, `error`)."""

    def __init__(self, request: str, error: GitHubError) -> None:
        super().__init__(request)
        self.request = request
        self.error = error


async def _same_name(client: GitHubClient, repo: str, owner: str) -> dict[str, Any] | None:
    """`owner`'s repository with the name of `repo` when it is a fork of `repo`: only a shortcut, None for any other
    answer that is no transient failure (a renamed fork's old name answers a redirect, HOT-56). Its `id` is marked
    where the response cache gave it (`ops.confirmed`), as on the way through the fork list (Review 2 of #4448)."""
    name = repo.split("/", 1)[1]
    try:
        answer = await client.request("GET", f"/repos/{owner}/{name}")
    except GitHubError as error:
        if passes_on(error):
            raise
        return None
    found = answer.data
    return ops.confirmed(answer) if isinstance(found, dict) and _forks(found, repo) else None


async def find(client: GitHubClient, repo: str, owner: str) -> dict[str, Any] | None:
    """The repository answer of `owner`'s fork of `repo`, None when there is none (module docstring): by the fork
    relation, whatever the fork's name. `Unreachable` and `LookupFailed` for the failures that `route` and
    `pull_route` name."""
    found = await _same_name(client, repo, owner)
    if found is not None:
        return found
    listing = f"GET /repos/{repo}/forks"
    try:
        listed = await client.items(f"/repos/{repo}/forks")
    except GitHubError as error:
        if passes_on(error):
            raise
        raise LookupFailed(listing, error) from None
    for item in listed:
        account = item.get("owner") if isinstance(item, dict) else None
        login_of = account.get("login") if isinstance(account, dict) else None
        named = item.get("full_name") if isinstance(item, dict) else None
        if not (isinstance(login_of, str) and login_of.lower() == owner.lower() and isinstance(named, str)):
            continue
        if not ops.REPO_RE.fullmatch(named):
            raise LookupFailed(listing, ops.invalid())
        try:
            answer = await client.request("GET", f"/repos/{named}")
        except GitHubError as error:
            if passes_on(error):
                raise
            raise Unreachable(named, error) from None
        fork = ops.confirmed(answer) if isinstance(answer.data, dict) else answer.data  # its `id` marked if kept
        if not isinstance(fork, dict) or not isinstance(fork.get("full_name"), str):
            raise LookupFailed(f"GET /repos/{named}", ops.invalid())
        return fork
    return None


def _status(error: GitHubError) -> str:
    """GitHub's answer for a message: the HTTP status, or what was wrong with the answer."""
    if error.status is None:
        return "not a valid answer"
    return f"HTTP {error.status}"


async def _search(client: GitHubClient, repo: str, account: str, granted: str) -> dict[str, Any] | None:
    """`find` with its failures as the pre-check's refusals (module docstring)."""
    try:
        return await find(client, repo, account)
    except Unreachable as failed:
        values = {"login": account, "rights": granted, "fork": failed.fork, "status": _status(failed.error)}
        message = read_only(client, repo, "fork_unreachable", fork_url=f"{client.web_url}/{failed.fork}", **values)
        raise CheckFailed("repo_read_only", message=message) from None
    except LookupFailed as failed:
        values = {"login": account, "rights": granted, "request": failed.request, "status": _status(failed.error)}
        raise CheckFailed("upstream_error", message=read_only(client, repo, "lookup_failed", **values)) from None


def _named(found: Mapping[str, Any]) -> str:
    return ops.text(found.get("full_name"), ops.REPO_RE)


async def route(client: GitHubClient, repo: str, answer: Mapping[str, Any]) -> dict[str, Any] | None:
    """Where a write to `repo` goes (module docstring): None for the repository itself, else the fork's data. A
    company account's GitHub App never writes through a fork (`app_writes_itself`)."""
    if app_writes_itself(client):
        return None
    if may_push(answer):
        await reach.check_write(client, repo)
        return None
    account = await login(client)
    granted = rights(answer)
    found = await _search(client, repo, account, granted)
    if found is not None:
        fork = _named(found)
        if not may_push(found):
            message = read_only(client, repo, "fork_read_only", login=account, rights=granted, fork=fork)
            raise CheckFailed("repo_read_only", message=message)
        html = ops.text(found.get("html_url"), ops.URL_RE)
        routed = {"repo": fork, "owner": account, "create": False, "html_url": html, "rights": granted}
        # `id`: GitHub's ID of the fork, where the search answered it (`ensure_identified`), `id_kept` from the cache
        if (named := ops.repo_id(found)) is None:
            return routed
        return {**routed, "id": named, **({ops.KEPT_ID: True} if ops.kept_id(found) else {})}
    if answer.get("allow_forking") is False:
        raise CheckFailed("repo_read_only", message=read_only(client, repo, "no_forks", login=account, rights=granted))
    return {"repo": None, "owner": account, "create": True, "html_url": None, "rights": granted}


async def pull_route(client: GitHubClient, repo: str, answer: Mapping[str, Any], head: str) -> dict[str, Any]:
    """The fork a pull request comes from whose head lives there by the hub's word (module docstring)."""
    account, granted = await login(client), rights(answer)
    found = await _search(client, repo, account, granted)
    if found is None:
        raise _head_missing(client, repo, account, granted, "that account has no fork of it")
    fork = _named(found)
    path = f"/repos/{fork}/git/ref/heads/{quote(head, safe='/')}"
    try:
        there = await gitdata.tip(client, fork, head) is not None
    except GitHubError as error:
        if passes_on(error):
            raise
        values = {"login": account, "rights": granted, "request": f"GET {path}", "status": _status(error)}
        raise CheckFailed("upstream_error", message=read_only(client, repo, "lookup_failed", **values)) from None
    if not there:
        raise _head_missing(client, repo, account, granted, f"{fork} has no branch of that name")
    owner = ops.text(ops.obj(found.get("owner")).get("login"), ops.LOGIN_RE)
    return {"repo": fork, "head": f"{owner}:{head}"}


def _head_missing(client: GitHubClient, repo: str, account: str, granted: str, missing: str) -> CheckFailed:
    message = read_only(client, repo, "head_missing", login=account, rights=granted, missing=missing)
    return CheckFailed("not_found", message=message)


async def _ready(client: GitHubClient, fork: str, branch: str) -> bool:
    for delay in (0.0, *READY_DELAYS):
        if delay:
            await client.sleep(delay)
        try:
            if await gitdata.tip(client, fork, branch) is not None:
                return True
        except GitHubError as error:
            if error.kind != "conflict":  # GitHub's answer for a repository without a commit yet
                raise
    return False


async def ensure(client: GitHubClient, repo: str, routed: Mapping[str, Any]) -> tuple[str, str]:
    """The fork's full name and web URL, created first when the pre-check found none (module docstring)."""
    fork, html, _id = await ensure_identified(client, repo, routed)
    return fork, html


async def ensure_identified(client: GitHubClient, repo: str, routed: Mapping[str, Any]) -> tuple[str, str, int | None]:
    """`ensure` with GitHub's ID of the fork, as the pre-check's search or the creation answered it; None where neither
    named one (a pre-check of a runner before it)."""
    if not routed.get("create"):
        named = ops.text(routed.get("repo"), ops.REPO_RE), ops.text(routed.get("html_url"), ops.URL_RE)
        return *named, ops.repo_id(routed)
    try:
        answer = await client.request("POST", f"/repos/{repo}/forks", body={"default_branch_only": False})
    except GitHubError as error:
        if refused_here(error) or error.kind not in REFUSED or error.sso:
            raise
        values = {"login": str(routed.get("owner")), "rights": str(routed.get("rights", "pull"))}
        raise OperationFailed("repo_read_only", message=read_only(client, repo, "fork_refused", **values)) from None
    found = ops.obj(answer.data)
    fork, html = _named(found), ops.text(found.get("html_url"), ops.URL_RE)
    default = found.get("default_branch")
    if isinstance(default, str) and not await _ready(client, fork, default):
        raise OperationFailed("upstream_error", retryable=True, message=NOT_READY)
    return fork, html, ops.repo_id(found)


async def sync(client: GitHubClient, fork: str, branch: str) -> None:
    """Bring the fork's `branch` to the state of the repository it was forked from (module docstring)."""
    try:
        await client.request("POST", f"/repos/{fork}/merge-upstream", body={"branch": branch})
    except GitHubError as error:
        if refused_here(error) or error.kind not in KEEP:
            raise
