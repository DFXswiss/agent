"""The reads of a session's GitHub operations the hub answers from its mirror (ADR-2032 packages S9b to S9e; hub side
`agent_hub.ghmirror.sessionread` and `sessionchecks`, docs/platform/github-request-inventory/session-reads.md).

The device decides nothing (E-76): it asks the hub's route with the operation's session and ID and carries out the
answer. With `kept` true the operation takes the facts, in the shape GitHub's own answer has; with `kept` false, and
from a hub without the route (`404`), it reads GitHub as before. `projecting` - a delivery of the repository is stored
and not in the mirror yet - is asked again after each of `AGAIN` before GitHub is read, with the `through` of that
answer: the last delivery the read waits for, so everything that had arrived when it first asked is in the answer. A
hub out of reach is `hub_unreachable` and retried by the pipeline; another refusal and an answer outside the contract
are `upstream_error` (as `hubpull.brief`, ADR-820 section 4).

- `pull`: the pull request as GitHub's REST answer names it, with `mergeable_state` as the hub's display word
  (`hubpull.merge_state`: `dirty`, `draft`, `unstable`, `clean`; `unknown` while the merge state is).
- `comments`, `reviews`: the whole list, page by page (`next`). A list whose `total` or `version` changed between two
  pages is no list GitHub ever had, so GitHub is read instead.
- `checks`, `runs`: the checks of a commit and its newest workflow runs (S9d, S9e), named by a full SHA or a branch or
  by the number of a pull request. The answer's `head_sha` names the commit.
- `pulls`: a page of the open pull requests by their creation, GitHub's default list, as the list's entries.
- `files`: the changed files with their patches. The hub holds no patch (E-67), so GitHub is asked for the comparison
  of the pull request's base and head commit named by their SHAs, which never changes and is kept for good
  (`quota.immutable`): one request per head, none for a second read. It is taken only when it lists exactly the
  `changed_files` GitHub counted for the pull request and at most `COMPARE_FILES`, GitHub's bound of a comparison's
  list; else None, and the caller reads the pull request's own list.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

from agent_runner.github import hubpull, ops
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

PULL = "/v1/device/github-mirror/{owner}/{name}/pulls/{number}?session={session}&operation={operation}"
COMMENTS = (
    "/v1/device/github-mirror/{owner}/{name}/issues/{number}/comments"
    "?session={session}&operation={operation}&after={after}"
)
REVIEWS = (
    "/v1/device/github-mirror/{owner}/{name}/pulls/{number}/reviews"
    "?session={session}&operation={operation}&after={after}"
)
CHECKS = "/v1/device/github-mirror/{owner}/{name}/checks?session={session}&operation={operation}&{key}={value}"
RUNS = "/v1/device/github-mirror/{owner}/{name}/actions/runs?session={session}&operation={operation}&{key}={value}"
PULLS = (
    "/v1/device/github-mirror/{owner}/{name}/pulls"
    "?session={session}&operation={operation}&direction={direction}&page={page}&per_page={per_page}{base}"
)
REASONS = frozenset({"session", "access", "scope", "not_current", "projecting", "incomplete", "written"})
PROJECTING = "projecting"
AGAIN = (1.0, 2.0)
"""Seconds before the second and the third question while a delivery is on its way into the mirror, whose projector
takes the stored deliveries every second."""
NO_ROUTE = 404
COMPARE_FILES = 300
UNREACHABLE = "The platform could not reach the hub for the state of the pull request; try again."
REFUSED = "The hub refused the read of the pull request's state ({code}); nothing was read."
BROKEN = "The hub answered the read of the pull request's state with something that is not its contract."


def broken() -> OperationFailed:
    return OperationFailed("upstream_error", message=BROKEN)


async def ask(ctx: OperationContext, target: str, repo: str, **named: object) -> Mapping[str, Any] | None:
    """The hub's kept answer of the route `target` for `repo`, None: read GitHub (module docstring)."""
    sync = runtime(ctx.context)
    owner, _, name = repo.partition("/")
    if sync is None or not owner or not name:
        return None
    path = target.format(
        owner=quote(owner), name=quote(name), session=ctx.session.id, operation=ctx.operation.id, **named
    )
    asked = path
    delays = iter(AGAIN)
    while True:
        try:
            answer = await sync.client.request("GET", asked)
        except HubTransportError:
            raise OperationFailed("hub_unreachable", retryable=True, message=UNREACHABLE) from None
        except HubRefusal as refused:
            if refused.status == NO_ROUTE:
                return None
            if refused.status == 429 or refused.status >= 500:
                raise OperationFailed("hub_unreachable", retryable=True, message=UNREACHABLE) from None
            raise OperationFailed("upstream_error", message=REFUSED.format(code=refused.code)) from None
        if isinstance(answer, Mapping) and answer.get("kept") is True:
            return answer
        if not isinstance(answer, Mapping) or answer.get("kept") is not False or answer.get("reason") not in REASONS:
            raise broken()
        delay = next(delays, None)  # None after the last wait: this answer is the last one
        if answer["reason"] != PROJECTING or delay is None:
            return None
        if type(answer.get("through")) is not int:
            raise broken()
        asked = f"{path}&through={answer['through']}"
        await asyncio.sleep(delay)


async def pull(ctx: OperationContext, repo: str, number: int) -> dict[str, Any] | None:
    """The pull request from the hub in the shape of GitHub's REST answer, None: read GitHub."""
    answer = await ask(ctx, PULL, repo, number=number)
    if answer is None:
        return None
    found = answer.get("pull")
    if not isinstance(found, Mapping) or found.get("number") != number:
        raise broken()
    word = "unknown"
    if found.get("mergeable") is not None:
        conflict = "clean" if found["mergeable"] else "conflict"
        word = hubpull.merge_state({**found, "mergeable": conflict})
    return {**found, "mergeable_state": word}


async def _listed(ctx: OperationContext, target: str, key: str, repo: str, number: int) -> list[Any] | None:
    found: list[Any] = []
    after, seen = 0, None
    while True:
        answer = await ask(ctx, target, repo, number=number, after=after)
        if answer is None:
            return None
        page, state, following = answer.get(key), (answer.get("total"), answer.get("version")), answer.get("next")
        if not isinstance(page, list) or (seen is not None and state != seen):
            if isinstance(page, list):
                return None  # the list changed between two pages
            raise broken()
        seen = state
        found.extend(page)
        if following is None:
            if len(found) != state[0]:
                raise broken()
            return found
        if type(following) is not int or following <= after:
            raise broken()
        after = following


async def comments(ctx: OperationContext, repo: str, number: int) -> list[Any] | None:
    """Every comment of the pull request, oldest first, None: read GitHub."""
    return await _listed(ctx, COMMENTS, "comments", repo, number)


async def reviews(ctx: OperationContext, repo: str, number: int) -> list[Any] | None:
    """Every review of the pull request, oldest first, None: read GitHub."""
    return await _listed(ctx, REVIEWS, "reviews", repo, number)


async def _of_commit(
    ctx: OperationContext, target: str, repo: str, lists: tuple[str, ...], named: str | int
) -> Mapping[str, Any] | None:
    key = "number" if isinstance(named, int) else "ref"
    answer = await ask(ctx, target, repo, key=key, value=quote(str(named), safe=""))
    if answer is not None and not all(isinstance(answer.get(name), list) for name in lists):
        raise broken()
    return answer


async def checks(ctx: OperationContext, repo: str, ref: str) -> Mapping[str, Any] | None:
    """`{head_sha, check_runs, statuses}` of the commit `ref` names, None: read GitHub."""
    return await _of_commit(ctx, CHECKS, repo, ("check_runs", "statuses"), ref)


async def runs(ctx: OperationContext, repo: str, named: str | int) -> Mapping[str, Any] | None:
    """`{head_sha, total, runs}` of the commit `named`: a ref, or the number of a pull request for its head; None: read
    GitHub. `failed` of a run says whether one of its finished jobs did not succeed."""
    return await _of_commit(ctx, RUNS, repo, ("runs",), named)


async def pulls(ctx: OperationContext, repo: str, query: Mapping[str, str | int]) -> Mapping[str, Any] | None:
    """`{pulls, next_page}` of GitHub's list `query` (`pull_list`), None: read GitHub. The hub answers the open ones by
    their creation; for any other list it is not asked."""
    if query["state"] != "open" or query["sort"] != "created":
        return None
    named = {name: query[name] for name in ("direction", "page", "per_page")}
    base = f"&base={quote(str(query['base']), safe='')}" if "base" in query else ""
    answer = await ask(ctx, PULLS, repo, base=base, **named)
    if answer is not None and not (isinstance(answer.get("pulls"), list) and "next_page" in answer):
        raise broken()
    return answer


async def files(client: GitHubClient, repo: str, found: Mapping[str, Any]) -> list[Any] | None:
    """The changed files of the pull request `found` (the hub's, `pull`) from the comparison of its commits, None:
    read the pull request's own list (module docstring)."""
    count = found.get("changed_files")
    if type(count) is not int or count > COMPARE_FILES:
        return None
    base, head = ops.obj(found.get("base")).get("sha"), ops.obj(found.get("head")).get("sha")
    try:
        answer = await client.request("GET", f"/repos/{repo}/compare/{base}...{head}")
    except GitHubError as error:
        if error.kind == "not_found":
            return None  # a commit GitHub no longer names in this repository
        raise
    listed = ops.obj(answer.data).get("files")
    return listed if isinstance(listed, list) and len(listed) == count else None
