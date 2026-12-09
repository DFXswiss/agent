"""The pull request of a task in the working mode `coordinator` is updated, never replaced (ADR-840 section 5).

`checked(request)` is the pre-check of `github.create_pull_request` (`op_prechecks.PRECHECKS`, behind
`identity.resolved`): first the type's text and repository check (`text_gate.checked`), then - only while the task of
the requesting session has the mode `coordinator` on (`modes.state.active`) - the refusal of a replacement:

1. the task's pull requests in the request's repository (case folded): `results.task_pulls` of this device, and when
   it names none there, with the hub's registration of another device (a session that moved devices);
2. none: the request goes through (the task's first pull request);
3. each of them is read on GitHub (`GET /repos/{repo}/pulls/{number}`); an open one with the request's head branch and
   base lets the request through - GitHub answers with that pull request (`existing`), also when a session on a new
   device announces it again; once it is closed, a new pull request with the same head is a replacement too;
4. otherwise `rights_denied` with `REFUSED`, naming the newest of them: registered `rejected`, never executed.

Without the mode nothing is read. A GitHub error while reading fails the check (`upstream_error` and the refusals of
`reach`), and so does a hub that does not answer (`results.task_pulls` with `strict`: `upstream_error` with the
sentence of `device_api.HUB_UNAVAILABLE`); neither refuses
the request as a replacement, and neither lets it through as the task's first pull request.
"""

from __future__ import annotations

from typing import Any, cast

from agent_runner.github import access, ops, reach, text_gate
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.github.precheck import ACCESS_FAILED
from agent_runner.modes import state
from agent_runner.operations import results
from agent_runner.operations.extensions import CheckFailed, PrecheckRequest, PrecheckResult
from agent_runner.orgs.db import session as store_session
from agent_runner.queries.rights import ReadRefused
from agent_runner.sync.runtime import SyncRuntime, runtime

MODE = "coordinator"
REFUSED = (
    "While the working mode coordinator is on, this task's pull request https://github.com/{repo}/pull/{number} is"
    " updated, never replaced: push to its branch and resolve a conflict there (github.merge_base, or github.rebase for"
    " your own fork branch). A person may switch the mode off for a new pull request."
)


async def checked(request: PrecheckRequest) -> PrecheckResult:
    """`text_gate.checked`, then the refusal of a replacement (module docstring)."""
    result = await text_gate.checked(request)
    await refuse_replacement(request)
    return result


async def refuse_replacement(request: PrecheckRequest) -> None:
    session = request.session
    async with store_session(request.context.pool) as conn:
        if MODE not in await state.active(conn, session.task_id):
            return
    repo = str(request.params["repo"]).lower()
    numbers = await _numbers(request, repo, hub=False) or await _numbers(request, repo, hub=True)
    if not numbers:
        return
    head, base = str(request.params["head"]), str(request.params["base"])
    async with access.client(request) as github:
        for number in numbers:
            if await _same(github, repo, number, head, base):
                return
    raise CheckFailed("rights_denied", message=REFUSED.format(repo=repo, number=numbers[0]))


async def _numbers(request: PrecheckRequest, repo: str, *, hub: bool) -> list[int]:
    """The numbers of the task's pull requests in `repo`, newest (highest) first. The hub is read strictly: a hub that
    does not answer fails the check (`upstream_error`) instead of letting a replacement through as "no pull request"."""
    session = request.session
    storage_key = cast(SyncRuntime, runtime(request.context)).storage_key
    try:
        found = await results.task_pulls(
            request.context,
            request.context.pool,
            session.task_id,
            wg_id=session.wg_id,
            storage_key=storage_key,
            hub=hub,
            strict=True,
        )
    except ReadRefused as refused:  # `device_api.HUB_UNAVAILABLE` with its sentence
        raise CheckFailed("upstream_error", message=refused.message) from None
    return sorted((number for name, number in found if name == repo), reverse=True)


async def _same(github: GitHubClient, repo: str, number: int, head: str, base: str) -> bool:
    try:
        answer = await github.request("GET", f"/repos/{repo}/pulls/{number}")
    except GitHubError as error:
        refused = reach.refusal(github, repo, error)
        if refused is not None:
            raise refused from None
        raise CheckFailed("upstream_error", message=ACCESS_FAILED) from None
    data: dict[str, Any] = ops.obj(answer.data)
    head_ref, base_ref = ops.obj(data.get("head")).get("ref"), ops.obj(data.get("base")).get("ref")
    return data.get("state") == "open" and head_ref == head and base_ref == base
