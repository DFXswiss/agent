"""A task's branch lies in the repository itself whenever an account of the task may write it (HOT-33 addendum of
2026-12-31, ADR-078 addendum of 2026-12-31).

The platform starts no light checks for a pull request from a fork, so its heavy runs stay refused and the hub never
merges it. The way through a fork (`fork.route`) is therefore the last one. **The hub decides** which account writes and
whether a branch stays in a fork (`GET /v1/device/core-writer/{owner}/{name}`, `agent_hub.pulls.device_writer`); this
module asks and carries the answer out (E-76). It reads nothing from GitHub (E-93): GitHub's answer that the acting
account may only read the repository is the one the pre-check has already.

- `writes_here` before `github.create_branch`, `github.commit`, `github.push` and `github.create_pull_request` look for
  a fork;
- `changes_here` before `github.update_pull_request` and `github.update_issue` change what GitHub leaves to the author
  of a pull request and to accounts that write the repository.

With the request go two facts: whether the task's own operations made the branch, or the commit to push, in a fork
(`_in_fork`; the signed results of another device count where the session moved), and whether the acting identity was chosen (`identity.Resolved.chosen`).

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
from agent_runner.github import fork, identity
from agent_runner.github.client import GitHubClient
from agent_runner.operations import results
from agent_runner.operations.extensions import CheckFailed, PrecheckRequest
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import SyncRuntime, runtime

TARGET = "/v1/device/core-writer/{owner}/{name}?{query}"
NO_ROUTE = 404
PULL_TYPE = "github.create_pull_request"
UPDATE_TYPE = "github.update_pull_request"
ISSUE_TYPE = "github.update_issue"
CHANGE_TYPES = frozenset({UPDATE_TYPE, ISSUE_TYPE})
"""The types that change a pull request that exists (`changes_here`)."""
REASONS = frozenset({"session", "not_core", "fork", "chosen", "author", "no_writer"})
"""The reasons of an answer without a writer (`contracts/api/device-core-writer.response.json`)."""
RECORD_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
LOGIN_RE = re.compile(r"[A-Za-z0-9-]{1,100}\[bot\]")
UNREACHABLE = "The platform could not reach the hub for the account that writes the repository; try again."
REFUSED = "The hub refused to name the account that writes the repository ({code}); nothing was written."
BROKEN = "The hub named the account that writes the repository with something that is not its contract."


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
    facts = {"act": "pull" if request.operation.type == PULL_TYPE else "branch"}
    if branch is not None:
        facts["branch"] = branch
        if await _in_fork(request, repo, branch, commit):
            facts["fork"] = "1"
    writer = await _named(request, repo, facts)
    if writer is not None:
        raise identity.WriterNeeded(fork.read_only(client, repo, "branch_here", rights=fork.rights(answer)), writer)


async def changes_here(request: PrecheckRequest, client: GitHubClient, repo: str, answer: dict[str, Any]) -> None:
    """`identity.WriterNeeded` when the acting identity may only read `repo` and the operation changes a pull request
    the account the hub names opened (module docstring)."""
    if fork.app_writes_itself(client) or fork.may_push(answer) or not _changes(request, answer):
        return
    number = str(request.params["number"])
    writer = await _named(request, repo, {"act": "change", "number": number})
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


async def _in_fork(request: PrecheckRequest, repo: str, branch: str, commit: str | None) -> bool:
    """The task's own operations made the commit to push in a fork (`results.commit_result`), or, without such a commit,
    moved the branch in one last (`results.branch_fork`), on whichever device they ran."""
    context, task = request.context, request.session.task_id
    kept: dict[str, Any] = {
        "wg_id": request.session.wg_id,
        "storage_key": cast(SyncRuntime, runtime(context)).storage_key,
    }
    if commit is not None:
        made = await results.commit_result(context, context.pool, task, commit, **kept)
        if made is not None:
            return made.get("fork") is not None
    return await results.branch_fork(context, context.pool, task, repo, branch, **kept)


async def _named(request: PrecheckRequest, repo: str, facts: Mapping[str, str]) -> identity.Writer | None:
    """The account the hub names for `facts` (module docstring), None for an answer without one."""
    owner, _, name = repo.partition("/")
    query = {"session": str(request.session.id), **facts}
    if identity.current().chosen:
        query["chosen"] = "1"
    target = TARGET.format(owner=quote(owner), name=quote(name), query=urlencode(query))
    try:
        answer = await cast(SyncRuntime, runtime(request.context)).client.request("GET", target)
    except HubTransportError:
        raise CheckFailed("upstream_error", message=UNREACHABLE) from None
    except HubRefusal as refused:
        if refused.status == NO_ROUTE:
            return None  # a hub of before this route decides nothing here: the acting account, as before
        message = UNREACHABLE if cache.passing(refused) else REFUSED.format(code=refused.code)
        raise CheckFailed("upstream_error", message=message) from None
    found = answer.get("writer")
    if found is None and answer.get("reason") in REASONS:
        return None
    record, login = (found.get("identity"), found.get("login")) if isinstance(found, Mapping) else (None, None)
    if not (isinstance(record, str) and RECORD_RE.fullmatch(record)):
        raise CheckFailed("upstream_error", message=BROKEN)
    if not (isinstance(login, str) and LOGIN_RE.fullmatch(login)):
        raise CheckFailed("upstream_error", message=BROKEN)
    return identity.Writer(record, login)
