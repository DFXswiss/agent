"""A task's branch lies in the repository itself whenever an account of the task may write it (HOT-33 addendum of
2026-12-31, ADR-078 addendum of 2026-12-31).

The platform starts no light checks for a pull request from a fork, so its heavy runs stay refused and the hub never
merges it. The way through a fork (`fork.route`) is therefore the last one. **The hub decides** which account writes and
whether a branch stays in a fork (`GET /v1/device/core-writer/{owner}/{name}`, `agent_hub.pulls.device_writer`); this
module asks and carries the answer out (E-76). GitHub's answer that the acting account may only read the repository is
the one the pre-check has already; nothing else is read at GitHub for it (E-93).

- `writes_here` before `github.create_branch`, `github.commit`, `github.push` and `github.create_pull_request` look for
  a fork;
- `changes_here` before `github.update_pull_request` and `github.update_issue` change what GitHub leaves to the author
  of a pull request and to accounts that write the repository.

With the request go the device's facts: whether the task's own operations wrote the branch last, or made the commit to
push, in a fork or in the repository, and the event of that write (`_place`; the newest counts on whichever device of a
moved session it ran, and one that cannot be read is a fact of its own, `MISSING`), whether the acting identity was
chosen (`identity.Resolved.chosen`) and whether the operation itself named it, the login of the acting account, and the
record the task opened a pull request with here (`records.pull_opener`), which counts until the hub keeps that pull
request.

Where the branch lives is one fact of the answer, `home`: the repository (`REPOSITORY`) or the fork of the acting account
(`FORK`). This module concludes it from nothing else, neither from the reason nor from what a fork holds (Review 2 of
#5252), and an answer without it, of a hub of before the field, is no decision (`NO_HOME`).

An answer with a writer raises `identity.WriterNeeded` with exactly that record: the pre-check runs once more with it,
or is `repo_read_only` and names it where the acting account was chosen. With the reasons of `GOES_ON` the hub decided
that the acting account goes on, and `home` where.

Everything else is no decision, and without one nothing is written and nothing goes to a fork: the operation fails
visibly (`upstream_error`) and says what is missing and what helps. So it is with a hub that does not know where the
branch is (`unknown`) or which App reaches the repository (`unread`, and an account named without `installed` true,
`_writer`), one that names no place because of the missing history (`history`), one that does not know the session
(`session`), one of before this route (`404`) or of before `home`, and one that cannot answer now.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, cast
from urllib.parse import quote, urlencode

from agent_runner.credentials import cache
from agent_runner.github import fork, identity
from agent_runner.github.client import GitHubClient
from agent_runner.operations import records, results
from agent_runner.operations.extensions import CheckFailed, PrecheckRequest
from agent_runner.orgs.db import session as store_session
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import SyncRuntime, runtime

TARGET = "/v1/device/core-writer/{owner}/{name}?{query}"
NO_ROUTE = 404
PULL_TYPE = "github.create_pull_request"
UPDATE_TYPE = "github.update_pull_request"
ISSUE_TYPE = "github.update_issue"
CHANGE_TYPES = frozenset({UPDATE_TYPE, ISSUE_TYPE})
"""The types that change a pull request that exists (`changes_here`)."""
FORK, HERE, WROTE = "fork", "here", "wrote"
"""The facts where the task's own operations wrote a branch, and by which event (`_place`)."""
MISSING = "missing"
"""The fact that `_place` could not be read: the hub decides what that means, never this module (E-76)."""
REPOSITORY = "repository"
"""The two values of `home` (module docstring): this and `FORK`. With `REPOSITORY` no fork is looked for
(`precheck.repo_access`, E-93)."""
GOES_ON = frozenset({"fork", "chosen", "no_writer"})
"""The reasons of an answer without a writer with which the acting account goes on (`device_writer.REASONS`)."""
RECORD_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
BOT_RE = re.compile(r"[A-Za-z0-9-]{1,100}\[bot\]")
LOGIN_RE = re.compile(r"[A-Za-z0-9_-]{1,100}")
"""The login of an App the hub names, and of an acting account as the hub takes it."""
UNREACHABLE = "The platform could not reach the hub for the account that writes the repository; try again."
REFUSED = "The hub refused to name the account that writes the repository ({code}); nothing was written."
BROKEN = "The hub named the account that writes the repository with something that is not its contract."
NO_ROUTE_TEXT = (
    "This hub does not name the account that writes the repository yet, because it is older than this runner; nothing"
    " was written. Try again once the hub is updated."
)
NO_HOME = (
    "This hub does not say yet where the branch lives, in the repository or in a fork, because it is older than this"
    " runner; nothing was written. Try again once the hub is updated."
)
NO_SESSION = "The hub does not know this session on this device; nothing was written. Try again."
UNKNOWN = (
    "The platform does not know whether this branch is in the repository or in a fork; nothing was written. Push the"
    " branch with this task, or name the account to go on with in the parameter github_identity: an App that writes the"
    " repository for a branch there, the account of the fork for a branch in its fork."
)
UNREAD = (
    "The platform does not know which GitHub App of the workgroup reaches the repository; nothing was written. Name the"
    " account to go on with in the parameter github_identity: an App that writes the repository, or the account whose"
    " fork is meant."
)
UNPLACED = (
    "The platform could not read where the task wrote this branch on another device, the repository or a fork; nothing"
    " was written. Try again, or name the account to go on with in the parameter github_identity: an App that writes"
    " the repository for a branch there, the account of the fork for a branch in its fork."
)
UNDECIDED = {"session": NO_SESSION, "unknown": UNKNOWN, "unread": UNREAD, "history": UNPLACED}
"""The reasons with which the hub decided nothing, each with the text of the refusal."""


async def writes_here(
    request: PrecheckRequest,
    client: GitHubClient,
    repo: str,
    answer: dict[str, Any],
    *,
    branch: str | None = None,
    commit: str | None = None,
) -> str | None:
    """`identity.WriterNeeded` when the acting identity may only read `repo` and the hub names the account that writes
    it (module docstring). `branch`: the branch the operation goes on with, None for a new one; `commit`: the commit a
    push moves it to. Else where the hub says the branch lives (`REPOSITORY`, only for a new pull request, or `FORK`),
    None when the hub was not asked because the account writes the repository itself."""
    if fork.app_writes_itself(client) or fork.may_push(answer):
        return None
    facts = {"act": "pull" if request.operation.type == PULL_TYPE else "branch"}
    if branch is not None:
        facts["branch"] = branch
        try:
            facts.update(await _place(request, repo, branch, commit))
        except results.Unread:
            facts[MISSING] = "1"
        if client.login is not None and LOGIN_RE.fullmatch(client.login):
            facts["login"] = client.login
    decided = await _decided(request, repo, facts)
    if isinstance(decided, str):
        return decided
    raise identity.WriterNeeded(fork.read_only(client, repo, "branch_here", rights=fork.rights(answer)), decided)


async def changes_here(request: PrecheckRequest, client: GitHubClient, repo: str, answer: dict[str, Any]) -> None:
    """`identity.WriterNeeded` when the acting identity may only read `repo` and the operation changes a pull request
    the account the hub names opened (module docstring)."""
    if fork.app_writes_itself(client) or fork.may_push(answer) or not _changes(request, answer):
        return
    number = str(request.params["number"])
    facts = {"act": "change", "number": number}
    async with store_session(request.context.pool) as conn:
        opened = await records.pull_opener(conn, request.session.task_id, repo, int(number))
    if opened is not None:
        facts["opened"] = opened
    writer = await _decided(request, repo, facts)
    if isinstance(writer, identity.Writer):
        values = {"rights": fork.rights(answer), "author": writer.login, "number": number}
        raise identity.WriterNeeded(fork.read_only(client, repo, "author_here", **values), writer)


def _changes(request: PrecheckRequest, answer: dict[str, Any]) -> bool:
    """The operation changes what GitHub leaves to the author and to writers: title, text and the way back to a draft
    (`draft` false writes nothing on the device), or the state, which the role triage may change as well."""
    params = request.params
    if request.operation.type == ISSUE_TYPE:
        permissions = answer.get("permissions")
        return "state" in params and not (isinstance(permissions, dict) and permissions.get("triage") is True)
    return "title" in params or "body" in params or params.get("draft") is True


async def _place(request: PrecheckRequest, repo: str, branch: str, commit: str | None) -> dict[str, str]:
    """Where the task's operations made the commit to push (`results.commit_result`), or, without such a commit, wrote
    the branch last (`results.branch_fork`), on whichever device they ran, as the facts of the request: `FORK`, or
    `HERE` for the repository, and for a write of the branch `WROTE`, the event whose time the hub compares with a
    deletion; empty for a branch they did not write. `results.Unread` when the operations of another device could not be
    read."""
    context, task = request.context, request.session.task_id
    kept: dict[str, Any] = {
        "wg_id": request.session.wg_id,
        "storage_key": cast(SyncRuntime, runtime(context)).storage_key,
    }
    if commit is not None:
        made = await results.commit_result(context, context.pool, task, commit, whole=True, **kept)
        if made is not None:
            return {HERE if made.get("fork") is None else FORK: "1"}
    found = await results.branch_fork(context, context.pool, task, repo, branch, **kept)
    return {} if found is None else {FORK if found[0] else HERE: "1", WROTE: found[1]}


async def _decided(request: PrecheckRequest, repo: str, facts: Mapping[str, str]) -> identity.Writer | str:
    """The account the hub names for `facts`, or where the branch lives while the acting account goes on (`GOES_ON`),
    `author` for a pull request no account of the workgroup opened; without a decision of the hub the operation is
    refused (module docstring)."""
    query = {"session": str(request.session.id), **facts}
    if identity.current().chosen:
        query["chosen"] = "1"
        if request.params.get("github_identity") is not None:
            query["named"] = "1"
    owner, _, name = repo.partition("/")
    target = TARGET.format(owner=quote(owner), name=quote(name), query=urlencode(query))
    try:
        answer = await cast(SyncRuntime, runtime(request.context)).client.request("GET", target)
    except HubTransportError:
        raise CheckFailed("upstream_error", message=UNREACHABLE) from None
    except HubRefusal as refused:
        if refused.status == NO_ROUTE:
            raise CheckFailed("upstream_error", message=NO_ROUTE_TEXT) from None
        message = UNREACHABLE if cache.passing(refused) else REFUSED.format(code=refused.code)
        raise CheckFailed("upstream_error", message=message) from None
    found, reason = answer.get("writer"), answer.get("reason")
    if found is None and reason in UNDECIDED:
        raise CheckFailed("upstream_error", message=UNDECIDED[reason])
    if facts["act"] == "change":  # no branch is written
        return "author" if found is None and reason == "author" else _writer(found)
    if "home" not in answer:
        raise CheckFailed("upstream_error", message=NO_HOME)
    home = answer["home"]
    if found is None and reason in GOES_ON and (home == FORK or (home == REPOSITORY and facts["act"] == "pull")):
        return str(home)
    if home != REPOSITORY:  # an account the hub names writes the repository, never a fork
        raise CheckFailed("upstream_error", message=BROKEN)
    return _writer(found)


def _writer(found: Any) -> identity.Writer:
    """The account of an answer that names one. Only one whose installation the hub knows (`installed` exactly true):
    the hub of #4889 also named an App it had not verified and left the look at GitHub to the runner of its time, which
    is no decision any more (`UNREAD`)."""
    named = found if isinstance(found, Mapping) else {}
    record, login, installed = named.get("identity"), named.get("login"), named.get("installed")
    sound = isinstance(record, str) and RECORD_RE.fullmatch(record) is not None
    sound = sound and isinstance(login, str) and BOT_RE.fullmatch(login) is not None
    if not sound or not isinstance(installed, bool):
        raise CheckFailed("upstream_error", message=BROKEN)
    if not installed:
        raise CheckFailed("upstream_error", message=UNREAD)
    return identity.Writer(cast(str, record), cast(str, login))
