"""A task's branch lies in the repository itself whenever an account of the task may write it (HOT-33 addendum of
2026-12-31, ADR-078 addendum of 2026-12-31).

The platform starts no light checks for a pull request from a fork, so its heavy runs stay refused and the hub never
merges it. The way through a fork (`fork.route`) is therefore the last one. **The hub decides** which account writes and
whether a branch stays in a fork (`GET /v1/device/core-writer/{owner}/{name}`, `agent_hub.pulls.device_writer`); this
module asks and carries the answer out (E-76). GitHub's answer that the acting account may only read the repository is
the one the pre-check has already. Where the hub keeps no answer of GitHub about the installation of the App it names
(`installed` false), the device looks with that App whether it may write the repository (`identity.writes`), the look
every write with an App needs; if not, it asks again and names the record as `passed`.

- `writes_here` before `github.create_branch`, `github.commit`, `github.push` and `github.create_pull_request` look for
  a fork;
- `changes_here` before `github.update_pull_request` and `github.update_issue` change what GitHub leaves to the author
  of a pull request and to accounts that write the repository.

With the request go the device's facts: whether the task's own operations wrote the branch last, or made the commit to
push, in a fork or in the repository (`_place`; the newest counts on whichever device of a moved session it ran, and one
that cannot be read refuses the operation visibly where the hub names an account, `UNPLACED`),
whether the acting identity was chosen (`identity.Resolved.chosen`), the login of the acting account, and the record the
task opened a pull request with here (`records.pull_opener`), which counts until the hub keeps that pull request.

The answer `unknown` is a new pull request whose head neither side knows: a person pushed it, to the repository or to
the acting account's fork alone. So is, outside the core repositories, a commit or push of a branch with an open pull
request of the acting account. The branch is found as always (`fork.pull_route`), only in the repository first
(`gitdata.tip`), because a fork holds copies of its branches. Found there, the hub is asked again with that fact and the
operation goes on in the repository; else the acting account's own way finds the fork.

An answer with a writer raises `identity.WriterNeeded` with exactly that record: the pre-check runs once more with it,
or is `repo_read_only` and names it where the acting account was chosen. Without a writer the acting account goes on as
before. A hub of before this route answers `404`, which is no writer. A hub that cannot answer now is `upstream_error`:
the operation fails visibly and is never sent to a fork for it.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, cast
from urllib.parse import quote, urlencode

from agent_runner.credentials import cache
from agent_runner.github import fork, gitdata, identity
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
UNKNOWN = "unknown"
FORK, HERE = "fork", "here"
"""The facts where the task's own operations wrote a branch (`_place`)."""
REASONS = frozenset({"session", "fork", "chosen", "author", "no_writer", UNKNOWN})
"""The reasons of an answer without a writer (`contracts/api/device-core-writer.response.json`)."""
RECORD_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
BOT_RE = re.compile(r"[A-Za-z0-9-]{1,100}\[bot\]")
LOGIN_RE = re.compile(r"[A-Za-z0-9_-]{1,100}")
"""The login of an App the hub names, and of an acting account as the hub takes it."""
UNREACHABLE = "The platform could not reach the hub for the account that writes the repository; try again."
REFUSED = "The hub refused to name the account that writes the repository ({code}); nothing was written."
BROKEN = "The hub named the account that writes the repository with something that is not its contract."
UNPLACED = (
    "The platform could not read where the task wrote this branch on another device, the repository or a fork; nothing"
    " was written. Try again, or name the account that writes the repository with the parameter github_identity"
    " ({identity}) when the branch belongs there."
)
"""`writes_here`: an account writes the repository, and a result of another device that names the branch's place is
missing. Without such an account the place changes nothing, so nothing is refused."""


async def writes_here(
    request: PrecheckRequest,
    client: GitHubClient,
    repo: str,
    answer: dict[str, Any],
    *,
    branch: str | None = None,
    commit: str | None = None,
) -> None:
    """`identity.WriterNeeded` when the acting identity may only read `repo` and the hub names the account that writes
    it (module docstring). `branch`: the branch the operation goes on with, None for a new one; `commit`: the commit a
    push moves it to."""
    if fork.app_writes_itself(client) or fork.may_push(answer):
        return
    facts, unread = {"act": "pull" if request.operation.type == PULL_TYPE else "branch"}, False
    if branch is not None:
        facts["branch"] = branch
        try:
            place = await _place(request, repo, branch, commit)
        except results.Unread:
            unread = True
        else:
            if place is not None:
                facts[place] = "1"
        if client.login is not None and LOGIN_RE.fullmatch(client.login):
            facts["login"] = client.login
    writer, reason = await _named(request, repo, facts)
    if reason == UNKNOWN and await gitdata.tip(client, repo, str(branch)) is not None:
        writer, _reason = await _named(request, repo, {**facts, HERE: "1"})
    if writer is not None and unread:
        raise CheckFailed("upstream_error", message=UNPLACED.format(identity=writer.identity))
    if writer is not None:
        raise identity.WriterNeeded(fork.read_only(client, repo, "branch_here", rights=fork.rights(answer)), writer)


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
    writer, _reason = await _named(request, repo, facts)
    if writer is not None:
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


async def _place(request: PrecheckRequest, repo: str, branch: str, commit: str | None) -> str | None:
    """Where the task's operations made the commit to push (`results.commit_result`), or, without such a commit, wrote
    the branch last (`results.branch_fork`), on whichever device they ran: `FORK`, `HERE` for the repository, None for a
    branch they did not write. `results.Unread` when the operations of another device could not be read."""
    context, task = request.context, request.session.task_id
    kept: dict[str, Any] = {
        "wg_id": request.session.wg_id,
        "storage_key": cast(SyncRuntime, runtime(context)).storage_key,
    }
    if commit is not None:
        made = await results.commit_result(context, context.pool, task, commit, whole=True, **kept)
        if made is not None:
            return HERE if made.get("fork") is None else FORK
    forked = await results.branch_fork(context, context.pool, task, repo, branch, **kept)
    return None if forked is None else FORK if forked else HERE


async def _named(
    request: PrecheckRequest, repo: str, facts: Mapping[str, str]
) -> tuple[identity.Writer | None, str | None]:
    """The account the hub names for `facts` (module docstring), or None with the reason of an answer without one; no
    reason comes from a hub of before the route. A named App that may not write the repository is passed over."""
    query = {"session": str(request.session.id), **facts}
    if identity.current().chosen:
        query["chosen"] = "1"
    while True:
        writer, reason = await _asked(request, repo, query)
        if writer is None or writer.installed or await identity.writes(request, writer, repo):
            return writer, reason
        if writer.identity <= query.get("passed", ""):  # the hub names them in the order of their IDs
            raise CheckFailed("upstream_error", message=BROKEN)
        query["passed"] = writer.identity


async def _asked(
    request: PrecheckRequest, repo: str, query: Mapping[str, str]
) -> tuple[identity.Writer | None, str | None]:
    """One answer of the hub (`_named`)."""
    owner, _, name = repo.partition("/")
    target = TARGET.format(owner=quote(owner), name=quote(name), query=urlencode(query))
    try:
        answer = await cast(SyncRuntime, runtime(request.context)).client.request("GET", target)
    except HubTransportError:
        raise CheckFailed("upstream_error", message=UNREACHABLE) from None
    except HubRefusal as refused:
        if refused.status == NO_ROUTE:
            return None, None  # a hub of before this route decides nothing here: the acting account, as before
        message = UNREACHABLE if cache.passing(refused) else REFUSED.format(code=refused.code)
        raise CheckFailed("upstream_error", message=message) from None
    found, reason = answer.get("writer"), answer.get("reason")
    if found is None and reason in REASONS:
        return None, reason
    named = found if isinstance(found, Mapping) else {}
    record, login, installed = named.get("identity"), named.get("login"), named.get("installed")
    if not (isinstance(record, str) and RECORD_RE.fullmatch(record)):
        raise CheckFailed("upstream_error", message=BROKEN)
    if not (isinstance(login, str) and BOT_RE.fullmatch(login) and isinstance(installed, bool)):
        raise CheckFailed("upstream_error", message=BROKEN)
    return identity.Writer(record, login, installed), None
