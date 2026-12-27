"""The reads of a session's GitHub operations the hub answers from its mirror (ADR-2032 packages S9b to S9e; hub side
`agent_hub.ghmirror.sessionread` and `sessionchecks`, docs/platform/github-request-inventory/session-reads.md).

The device decides nothing (E-76): it asks the hub's route with the operation's session and ID, and with `right_age`,
the seconds since GitHub itself answered the read this one replaces to the operation's identity (`rights`,
`GitHubClient.right_age`; left out when it never did), and carries out the answer. The hub answers only for what the
operation was registered for (`rights.field`) and only with a recent proof of that right, else `access`. With `kept`
true the operation takes the facts, in the shape GitHub's own answer has; with `kept` false, and from a hub without the
route (`404`), it reads GitHub as before. `projecting` - a delivery of the repository is stored and not in the mirror
yet - is asked again after each of `AGAIN` before GitHub is read, with the `through` of that answer: the last delivery
the read waits for, so everything that had arrived when it first asked is in the answer. A hub out of reach is
`hub_unreachable` and retried by the pipeline; another refusal and an answer outside the contract are `upstream_error`
(as `hubpull.brief`, ADR-820 section 4).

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
  list; else None, and the caller reads the pull request's own list. So it does where the identity may read pull
  requests but not `contents`, the right the comparison needs and the list does not: an App's token without it is not
  asked with at all, any other one GitHub refuses (`forbidden`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from typing import Any, NamedTuple
from urllib.parse import quote

from agent_runner.github import hubpull, ops, rights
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
LISTS: Mapping[str, tuple[str, ...]] = {CHECKS: ("check_runs", "statuses"), RUNS: ("runs",)}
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


class Asker(NamedTuple):
    """The reading operation with the client of its identity."""

    ctx: OperationContext
    client: GitHubClient


async def ask(asker: Asker, target: str, repo: str, reads: Iterable[str], **named: object) -> Mapping[str, Any] | None:
    """The hub's kept answer of the route `target` for `repo`, which takes the place of `reads` (`rights.READS`), None:
    read GitHub (module docstring)."""
    ctx = asker.ctx
    sync = runtime(ctx.context)
    owner, _, name = repo.partition("/")
    if sync is None or not owner or not name:
        return None
    path = target.format(
        owner=quote(owner), name=quote(name), session=ctx.session.id, operation=ctx.operation.id, **named
    )
    age = asker.client.right_age(repo, reads)
    path = path if age is None else f"{path}&right_age={age}"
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


async def pull(asker: Asker, repo: str, number: int) -> dict[str, Any] | None:
    """The pull request from the hub in the shape of GitHub's REST answer, None: read GitHub."""
    answer = await ask(asker, PULL, repo, (rights.PULL,), number=number)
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


async def _listed(asker: Asker, target: str, key: str, repo: str, number: int) -> list[Any] | None:
    # the read of the pull request too: `issues/{number}` of an issue alone proves nothing about pull requests
    reads = (rights.PULL, key)
    found: list[Any] = []
    after, seen = 0, None
    while True:
        answer = await ask(asker, target, repo, reads, number=number, after=after)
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


async def comments(asker: Asker, repo: str, number: int) -> list[Any] | None:
    """Every comment of the pull request, oldest first, None: read GitHub."""
    return await _listed(asker, COMMENTS, rights.COMMENTS, repo, number)


async def reviews(asker: Asker, repo: str, number: int) -> list[Any] | None:
    """Every review of the pull request, oldest first, None: read GitHub."""
    return await _listed(asker, REVIEWS, rights.REVIEWS, repo, number)


async def _of_commit(
    asker: Asker, target: str, repo: str, reads: Iterable[str], named: str | int
) -> Mapping[str, Any] | None:
    key = "number" if isinstance(named, int) else "ref"
    answer = await ask(asker, target, repo, reads, key=key, value=quote(str(named), safe=""))
    if answer is not None and not all(isinstance(answer.get(name), list) for name in LISTS[target]):
        raise broken()
    return answer


async def checks(asker: Asker, repo: str, ref: str) -> Mapping[str, Any] | None:
    """`{head_sha, check_runs, statuses}` of the commit `ref` names, None: read GitHub."""
    return await _of_commit(asker, CHECKS, repo, (rights.CHECK_RUNS, rights.STATUS), ref)


async def runs(asker: Asker, repo: str, named: str | int) -> Mapping[str, Any] | None:
    """`{head_sha, total, runs}` of the commit `named`: a ref, or the number of a pull request for its head; None: read
    GitHub. `failed` of a run says whether one of its finished jobs did not succeed."""
    # the head of a pull request is a fact of it; the commit of a ref needs no right of its own beside that to the runs,
    # which name it
    reads = (rights.PULL, rights.RUNS) if isinstance(named, int) else (rights.RUNS,)
    return await _of_commit(asker, RUNS, repo, reads, named)


async def pulls(asker: Asker, repo: str, query: Mapping[str, str | int]) -> Mapping[str, Any] | None:
    """`{pulls, next_page}` of GitHub's list `query` (`pull_list`), None: read GitHub. The hub answers the open ones by
    their creation; for any other list it is not asked."""
    if query["state"] != "open" or query["sort"] != "created":
        return None
    named = {name: query[name] for name in ("direction", "page", "per_page")}
    base = f"&base={quote(str(query['base']), safe='')}" if "base" in query else ""
    answer = await ask(asker, PULLS, repo, (rights.PULLS,), base=base, **named)
    if answer is not None and not (isinstance(answer.get("pulls"), list) and "next_page" in answer):
        raise broken()
    return answer


async def files(client: GitHubClient, repo: str, found: Mapping[str, Any]) -> list[Any] | None:
    """The changed files of the pull request `found` (the hub's, `pull`) from the comparison of its commits, None:
    read the pull request's own list (module docstring)."""
    count = found.get("changed_files")
    granted = client.app_permissions  # empty for a token that is no App's
    if type(count) is not int or count > COMPARE_FILES or (granted and "contents" not in granted):
        return None
    base, head = ops.obj(found.get("base")).get("sha"), ops.obj(found.get("head")).get("sha")
    try:
        answer = await client.request("GET", f"/repos/{repo}/compare/{base}...{head}")
    except GitHubError as error:
        if error.kind in ("not_found", "forbidden"):
            return None  # a commit GitHub no longer names in this repository, or no right to its contents
        raise
    listed = ops.obj(answer.data).get("files")
    return listed if isinstance(listed, list) and len(listed) == count else None
