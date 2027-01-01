"""`github.push` (05-runner.md section 12.1, 03-api.md section 9, ADR-015): a fast-forward ref update to a commit of an
earlier `github.commit` of the task (the formal checks ensure that), never forced.

Pre-check: `GET /repos/{r}` (access); its `html_url` is kept for the result URL. With a company account's GitHub App
(ADR-681 section 2) it also notes `workflows` when the push brings a change below `.github/workflows/` or its commit
holds a file there that differs from the default branch's (`_workflows`): only then the executor's installation token
asks for `workflows: write`.

Executor: the branch's commit now (`gitdata.tip`):

- missing -> the branch is created at the commit;
- already at the commit -> nothing to change (`identical`);
- otherwise the commit graph tells whether the commit follows it (`gitdata.contains`; `_made` for commits this client
  made): the branch is moved, else `non_fast_forward`.

The branch is created and moved over the Git protocol, from exactly the commit read before (`gitsend.move`, ADR-370
addendum of 2026-12-26), so none of these steps is a request GitHub counts against the REST quota. Where the protocol
does not answer, the same goes over REST: `GET /repos/{r}/git/ref/heads/{branch}`, `POST /repos/{r}/git/refs {ref:
refs/heads/<branch>, sha}`, `GET /repos/{r}/compare/{head}...{sha}` (`ahead` -> moved, `identical` -> nothing to change;
`behind`, `diverged` or no common history (`404`) -> `non_fast_forward`) and `PATCH /repos/{r}/git/refs/heads/{branch}
{sha, force: false}`, whose refusal names the reason.

When GitHub refuses the creation or the update (`422`: the branch appeared or moved in between) the ref is read again:
at the commit means an earlier attempt of this operation won (succeeded), anything else is `non_fast_forward`.
Result `{branch, sha, url, commits}` with `url` = `<html_url>/tree/<branch>` and `commits` GitHub's verification
`{verified, reason}` of every commit of the task the push brought onto the branch, newest first (`brought`, FIX-03;
empty when the branch was at the commit already), so the session checks that each is verified. The push of a merge
commit marks its preparation `pushed` (`merge_prep`, ADR-084 section 4).

`github.list_commits` (FIX-03, `list_commits`): every commit of a pull request with GitHub's verification - small
enough to read for any pull request, so a session checks the verification of its commits at any time.

An identity that may only read the repository pushes to its fork (HOT-33, the pre-check's `fork`; the fork is created
at execution when there is none yet, `fork.ensure`): the same steps run against the fork, `url` is the fork's and the
result names it (`fork`) - only while the hub names no account that writes the repository instead, as for a branch
that is in the fork already (`_here`, `branch_home.writes_here`). A merge commit made in the repository itself never
goes to a fork (`_merge_here`, #2596): the pre-check runs once more with the identity that writes the repository, else
it is `repo_read_only`.

The result also names `head_repo_id`, GitHub's immutable ID of the repository the branch moved in (the fork's, else
the repository's), as the pre-check's `GET /repos/{r}`, the search for the fork or its creation answered it; absent
where none named it. Where the response cache gave that answer without asking GitHub the result also names
`head_repo_id_kept` (`ops.confirmed`: the name may name a repository made anew since; such an ID excludes only a pull
request of another ID whose head names no repository, Review 2 of #4454). Only this device's plain `result` column
keeps both (`records.DEVICE_ONLY`): the session's answer and the event never name it. `contexts.involvement` finds
the push's pull request by it where the pull request's row names one too - a rename of the fork changes its name, never
its ID -, else by the names as before.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, cast
from urllib.parse import quote

from psycopg import AsyncConnection

from agent_runner import bulkio
from agent_runner.contexts import gittree
from agent_runner.contexts import store as context_store
from agent_runner.github import access, app, branch_home, fork, gitdata, gitsend, identity, merge_prep, objects, ops
from agent_runner.github.client import GitHubClient, GitHubError, refused_here
from agent_runner.operations import results
from agent_runner.operations.extensions import OperationContext, OperationFailed, PrecheckRequest, PrecheckResult
from agent_runner.orgs.db import session as store_session
from agent_runner.sync.runtime import SyncRuntime, runtime

NOT_FAST_FORWARD = "The branch is not an ancestor of the commit."
REFUSED_MOVE = "not a fast forward"
"""What GitHub's refusal of an update that is no fast-forward says (`Update is not a fast forward`)."""
MAX_BROUGHT = 100
"""The most commits whose verification a push names (`brought`)."""
REASON_RE = re.compile(r"^[a-z_]{1,64}$")
MAX_PULL_COMMITS = 250
"""GitHub lists at most this many commits of a pull request (`list_commits`)."""
MAX_COMPARE_FILES = 300
"""GitHub lists at most this many files of a compare (`workflows_between`)."""
MAX_DIRECTORY_FILES = 1000
"""GitHub lists at most this many entries of a directory (`_workflow_files`)."""
RENAMED = ("filename", "previous_filename")


async def check(request: PrecheckRequest) -> PrecheckResult:
    repo = str(request.params["repo"])
    async with access.client(request) as github:
        info, routed = await access.writable(github, repo, first=lambda found: _here(request, github, repo, found))
        url = ops.text(info.get("html_url"), ops.URL_RE)
        workflows = github.company_app is not None and await _workflows(github, repo, request.params, info)
    data: dict[str, Any] = {"html_url": url} if routed is None else {"html_url": url, "fork": routed}
    if routed is None and (named := ops.repo_id(info)) is not None:
        data["repo_id"] = named  # the repository's GitHub ID, the result's `head_repo_id`
        if ops.kept_id(info):
            data["repo_id_kept"] = True  # from the response cache: the result's `head_repo_id_kept`
    return PrecheckResult(data={**data, "workflows": True} if workflows else data)


async def _here(request: PrecheckRequest, github: GitHubClient, repo: str, info: dict[str, Any]) -> None:
    """Whether the push belongs in the repository itself, before its way through a fork is looked for: a merge commit
    made there (`_merge_here`), and every branch for which the hub names an account that writes the repository
    (`branch_home.writes_here`)."""
    await _merge_here(request, github, repo, info)
    branch, sha = str(request.params["branch"]), str(request.params["commit_sha"])
    await branch_home.writes_here(request, github, repo, info, branch=branch, commit=sha)


async def _merge_here(request: PrecheckRequest, github: GitHubClient, repo: str, info: Mapping[str, Any]) -> None:
    """A push of an identity that may only read the repository, before its way through a fork is looked for: a merge
    commit the task made in the repository itself (its `github.commit` result has a `merge_parent` and no `fork`)
    belongs on the pull request's branch there, so it needs an identity that writes the repository
    (`identity.WriterNeeded`). Decided from the commit's result, not from the session's preparation: also after the
    session moved to another device or checked out again, and for a merge commit of another session of the task."""
    if fork.app_writes_itself(github) or fork.may_push(info):
        return
    session, sha = request.session, str(request.params["commit_sha"])
    made = await results.commit_result(
        request.context,
        request.context.pool,
        session.task_id,
        sha,
        wg_id=session.wg_id,
        storage_key=cast(SyncRuntime, runtime(request.context)).storage_key,
    )
    if made is None or made.get("merge_parent") is None or made.get("fork") is not None:
        return
    values = {"login": await fork.login(github), "rights": fork.rights(info), "commit": sha}
    raise identity.WriterNeeded(fork.read_only(github, repo, "merge_here", **values))


async def _workflows(github: GitHubClient, repo: str, params: Mapping[str, Any], info: Mapping[str, Any]) -> bool:
    """Whether the push of a company account's App needs `workflows: write` (ADR-681 section 2: only then its token asks
    for it): the workflow files the push changes from the branch's head, or the default branch for a new branch, and
    those of the commit against the default branch's (`workflows_between`)."""
    default = _default_branch(info)
    base = await head(github, repo, str(params["branch"])) or default
    return await workflows_between(github, repo, base, str(params["commit_sha"]), default)


def _default_branch(info: Mapping[str, Any]) -> str | None:
    branch = info.get("default_branch")
    return branch if isinstance(branch, str) and branch else None


async def workflows_between(
    github: GitHubClient, repo: str, base: str | None, target: str, default: str | None
) -> bool:
    """Whether moving a ref of `repo` from `base` (a ref or SHA; None: nothing to compare with) to `target` needs
    `workflows: write` of an App's token (ADR-681 section 2). GitHub refuses the move without it in two cases:

    - it brings a change below `.github/workflows/` since the merge base of the two;
    - `target` holds a file there that the default branch (`default`) does not hold with the same content
      (`_beyond_default`), also when the move itself changes none: the branch is behind a workflow change of the
      default branch.

    Both are told by the trees of the three commits, which come over the Git protocol (`_changed`, ADR-370 addendum of
    2026-12-26). Where it does not answer, GitHub's comparison (`GET /repos/{r}/compare/{base}...{target}`) and lists of
    the directory are asked: a compare GitHub cannot answer, or one that lists `MAX_COMPARE_FILES` files (GitHub leaves
    the rest out) counts as a change; a transient failure or a refused token is passed on. No base counts as a change.
    Every write of a ref by a company account's App decides its widening with it (`github.push`, `github.create_branch`,
    `github.rebase`)."""
    if base is None:
        return True
    changed = await _changed(github, repo, base, target, default)
    if changed is not None:
        return changed
    try:
        answer = await github.request("GET", f"/repos/{repo}/compare/{_ref(base)}...{target}")
    except GitHubError as error:
        if error.retryable or error.kind == "unauthorized":
            raise
        return True
    files = ops.obj(answer.data).get("files")
    if not isinstance(files, list) or len(files) >= MAX_COMPARE_FILES:
        return True
    names = [str(item.get(key, "")) for item in files if isinstance(item, dict) for key in RENAMED]
    return any(name.startswith(app.WORKFLOWS) for name in names) or await _beyond_default(github, repo, default, target)


async def _changed(github: GitHubClient, repo: str, base: str, target: str, default: str | None) -> bool | None:
    """`workflows_between` from the commit graph and the listings of the merge base, `target` and the default branch's
    tip; None when the Git protocol does not give them."""
    named = [ref for ref in dict.fromkeys((base, default)) if ref is not None and ops.SHA_RE.fullmatch(ref) is None]
    try:
        refs = await gitdata.refs(github, repo, [gitsend.HEADS + ref for ref in named]) if named else {}
        tips = {ref: found.sha for ref in named if (found := refs.get(gitsend.HEADS + ref)) is not None}
        if len(tips) != len(named):
            return None
        common = await gitdata.merge_base(github, repo, tips.get(base, base), target)
    except gitdata.Unavailable:
        return None
    if common is None:
        return True
    tip = None if default is None else tips.get(default, default)
    await gitdata.listings(github, repo, [sha for sha in (common, target, tip) if sha is not None])
    before, after = await _kept_entries(github, repo, common), await _kept_entries(github, repo, target)
    theirs = frozenset[tuple[str, str]]() if tip is None else await _kept_workflows(github, repo, tip)
    if before is None or after is None or theirs is None:
        return None
    # The move compares with the mode: a file made executable is a change as well. The default branch by content alone.
    return before != after or not {(name, sha) for name, sha, _ in after} <= theirs


async def _beyond_default(github: GitHubClient, repo: str, default: str | None, target: str) -> bool:
    """Whether `target` holds a file below `.github/workflows/` that the tip of the default branch does not hold with
    the same content. GitHub names this rule for a release ("adds or modifies any file under .github/workflows/ relative
    to the repository's default branch") and applies it to the move of a ref as well. A file only the default branch
    holds does not count. An unknown default branch or a list GitHub cannot give counts as a difference."""
    mine = await _workflow_files(github, repo, target)
    if not mine:
        return mine is None
    theirs = None if default is None else await _workflow_files(github, repo, default)
    return theirs is None or not mine <= theirs


async def _workflow_files(github: GitHubClient, repo: str, ref: str) -> frozenset[tuple[str, str]] | None:
    """Name and object ID of every entry of `.github/workflows` at `ref` (`GET /repos/{r}/contents/{path}`; a directory
    in it is one entry, whose ID changes with its files); empty when there is none (`404`), None when GitHub cannot
    list them all. A transient failure or a refused token is passed on. A commit whose recursive listing the client
    keeps - `github.commit` keeps the one of every commit it makes (#2452) - is answered from it without a request."""
    found_here = await _kept_workflows(github, repo, ref)
    if found_here is not None:
        return found_here
    path = f"/repos/{repo}/contents/{app.WORKFLOWS.rstrip('/')}"
    try:
        answer = await github.request("GET", path, params={"ref": ref})
    except GitHubError as error:
        if error.retryable or error.kind == "unauthorized":
            raise
        return frozenset() if error.kind == "not_found" else None
    found = answer.data
    if not isinstance(found, list) or len(found) >= MAX_DIRECTORY_FILES:
        return None
    return frozenset((str(member(item, "name")), str(member(item, "sha"))) for item in found)


async def _kept_workflows(github: GitHubClient, repo: str, ref: str) -> frozenset[tuple[str, str]] | None:
    """`_workflow_files` of the commit `ref` from its kept listing, without a request; None when none is kept or `ref`
    is no full SHA."""
    entries = await _kept_entries(github, repo, ref)
    return None if entries is None else frozenset((name, sha) for name, sha, _ in entries)


async def _kept_entries(github: GitHubClient, repo: str, ref: str) -> frozenset[tuple[str, str, str]] | None:
    """Name, object ID and mode of every entry of `.github/workflows` of the commit `ref` from its kept listing,
    without a request; None when none is kept or `ref` is no full SHA. Two commits compare by all three: GitHub's
    comparison lists a file whose mode alone changed, so the kept listings have to tell it too."""
    if ops.SHA_RE.fullmatch(ref) is None:
        return None
    kept = await gitdata.kept(github, repo, ref)
    return None if kept is None else await bulkio.run(_listed_workflows, kept)


def _listed_workflows(raw: bytes) -> frozenset[tuple[str, str, str]] | None:
    """The entries of `.github/workflows` in the recursive listing `raw`, by name, object ID and mode; None for a
    listing GitHub cut or one in another form: the directory is read then. In the `bulkio` pool: a whole repository."""
    try:
        listing = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    items = member(listing, "tree")
    if member(listing, "truncated") is not False or not isinstance(items, list):
        return None
    found = [(str(member(item, "path")), str(member(item, "sha")), str(member(item, "mode"))) for item in items]
    found = [entry for entry in found if entry[0].startswith(app.WORKFLOWS)]
    below = [(path.removeprefix(app.WORKFLOWS), sha, mode) for path, sha, mode in found]
    return frozenset(entry for entry in below if "/" not in entry[0])


async def app_widens(github: GitHubClient, repo: str, base: str | None, target: str) -> bool:
    """`workflows_between` for a client of a company account's App, with the repository's default branch (`GET
    /repos/{r}`), which is also the base of a new ref (`base` None); False for every other client (no request)."""
    if github.company_app is None:
        return False
    default = _default_branch(ops.obj((await github.request("GET", f"/repos/{repo}")).data))
    return await workflows_between(github, repo, base or default, target, default)


async def app_widens_new_ref(github: GitHubClient, repo: str, target: str) -> bool:
    """`app_widens` for a new ref at `target`."""
    return await app_widens(github, repo, None, target)


def _ref(branch: str) -> str:
    return quote(branch, safe="/")


async def head(github: GitHubClient, repo: str, branch: str) -> str | None:
    """The commit of `branch` now, None when there is no such branch (`gitdata.tip`)."""
    return await gitdata.tip(github, repo, branch)


async def _settled(github: GitHubClient, repo: str, branch: str, current: str | None, sha: str) -> bool:
    """After a refused write: whether the branch is at the commit now all the same; `non_fast_forward` when it moved
    from `current`, where it was before. False when it did not move: GitHub's refusal is the answer."""
    now = await head(github, repo, branch)
    if now not in (sha, current):
        raise OperationFailed("non_fast_forward", message=NOT_FAST_FORWARD)
    return now == sha


async def _made(github: GitHubClient, repo: str, old: str, sha: str) -> dict[str, Any] | None:
    """The commits from `sha` back to `old` over first parents, in the form `listed` gives them, when this client made
    every one of them: GitHub's answer to the creation of a commit (`commit.keep_made`) names its parents and its
    verification, which a comparison would only repeat (ADR-370 addendum of 2026-12-26). None when `old` is not
    reached that way or GitHub did not call a commit verified when it was made: the comparison is asked then."""
    found: dict[str, Any] = {}
    current: object = sha
    while isinstance(current, str) and current != old and current not in found and len(found) < MAX_BROUGHT:
        made = await _created(github, repo, current)
        if made is None:
            return None
        found[current] = made
        current = member(made["parents"][0], "sha")
    return found if current == old else None


async def _created(github: GitHubClient, repo: str, sha: str) -> dict[str, Any] | None:
    """GitHub's answer to the creation of the commit `sha` by this client, in the form `listed` gives it (`_made`)."""
    raw = await github.kept(objects.commit_path(repo, sha), {})
    made = None if raw is None else json.loads(raw)
    parents, checked = member(made, "parents"), member(made, "verification")
    if not isinstance(parents, list) or not parents or member(checked, "verified") is not True:
        return None
    return {"sha": sha, "commit": {"verification": checked}, "parents": parents}


async def _fast_forward(github: GitHubClient, repo: str, current: str, sha: str) -> tuple[bool, dict[str, Any]]:
    """Whether `sha` is ahead of `current` (False when they are identical), with the commits known between them by SHA
    (for `brought`); `non_fast_forward` otherwise. Told by the commits this client made itself (`_made`), else by the
    commit graph (`gitdata.contains`), else by GitHub's compare (`listed`)."""
    made = await _made(github, repo, current, sha)
    if made is not None:
        return True, made
    try:
        follows = await gitdata.contains(github, repo, sha, current)
    except gitdata.Unavailable:
        return await _compared(github, repo, current, sha)
    if not follows:
        raise OperationFailed("non_fast_forward", message=NOT_FAST_FORWARD)
    return True, {}


async def _compared(github: GitHubClient, repo: str, current: str, sha: str) -> tuple[bool, dict[str, Any]]:
    """`_fast_forward` from GitHub's compare."""
    try:
        answer = await github.request("GET", f"/repos/{repo}/compare/{current}...{sha}")
    except GitHubError as error:
        if error.kind == "not_found":
            raise OperationFailed("non_fast_forward", message=NOT_FAST_FORWARD) from None
        raise
    data = ops.obj(answer.data)
    status = data.get("status")
    if status == "ahead":
        return True, listed(data)
    if status == "identical":
        return False, {}
    if status in ("behind", "diverged"):
        raise OperationFailed("non_fast_forward", message=NOT_FAST_FORWARD)
    raise ops.invalid()


def listed(compared: dict[str, Any]) -> dict[str, Any]:
    """The commits of a compare's answer by SHA, each the whole entry as GitHub lists it, kept only when it has a full
    SHA, a `commit.verification` object and a `parents` list - the two fields `brought` takes of a commit, so it reads
    none of them again (`GET /repos/{r}/commits/{sha}`); an entry without them is left out and read as before."""
    found: dict[str, Any] = {}
    commits = compared.get("commits")
    for item in commits if isinstance(commits, list) else []:
        sha = member(item, "sha")
        if (
            isinstance(sha, str)
            and ops.SHA_RE.fullmatch(sha)
            and isinstance(member(member(item, "commit"), "verification"), dict)
            and isinstance(member(item, "parents"), list)
        ):
            found[sha] = item
    return found


async def push(ctx: OperationContext, github: GitHubClient) -> dict[str, Any]:
    repo, branch = str(ctx.params["repo"]), str(ctx.params["branch"])
    sha = ops.text(ctx.params["commit_sha"], ops.SHA_RE)
    url = ops.text(ctx.data.get("html_url"), ops.URL_RE)
    routed, forked = ctx.data.get("fork"), None
    moved = ops.repo_id({"id": ctx.data.get("repo_id")})
    kept = ctx.data.get("repo_id_kept") is True
    if isinstance(routed, dict):
        forked, url, moved = await fork.ensure_identified(github, repo, routed)
        kept = not routed.get("create") and ops.kept_id(routed)  # a fork made now names its ID fresh
        repo = forked
    current = await head(github, repo, branch)
    before = _before(ctx.operation.id, current, sha)
    compared: dict[str, Any] = {}  # the commits the fast-forward's compare lists, taken by `brought`
    try:
        ahead = current is None
        if current is not None and current != sha:
            ahead, compared = await _fast_forward(github, repo, current, sha)
        if ahead and not await gitsend.move(github, repo, branch, current, sha, log=ctx.env.log):
            await _set(github, repo, branch, current, sha)
    except GitHubError as error:
        if refused_here(error) or error.kind not in ("unprocessable", "conflict"):
            raise
        if not await _settled(github, repo, branch, current, sha):
            if REFUSED_MOVE in error.message.lower():
                raise OperationFailed("non_fast_forward", message=NOT_FAST_FORWARD) from None
            raise
    async with store_session(ctx.context.pool) as conn:
        await merge_prep.pushed(conn, ctx.session.id, branch, sha)
        await gittree.record_push(conn, ctx.session.id, branch, sha)  # a base for checkpoints now (HOT-37)
        # an earlier session that made the commit rests: its answer is asked again (ADR-4681 section 8), and so is that
        # of this one, whose turn may have ended before the push did
        made = await _save(ctx, conn, branch, {sha})
        asked = await context_store.ask_again(conn, [ctx.session.id], at=datetime.now(UTC))
    if made or asked:
        gittree.saved(ctx.context)
    commits: list[dict[str, Any]] = []
    # every commit of the task, also those made on another device before the session moved
    operation = ctx.operation
    mine = await results.own_commits(
        ctx.context, ctx.context.pool, operation.task_id, wg_id=operation.wg_id, storage_key=ctx.env.storage_key
    )
    if current != sha:
        commits = await brought(github, repo, sha, current, mine, compared=compared)
    reached: Ahead = (None, None) if forked is not None else await _ahead(github, repo, sha)
    bounds, base = _bounds(sha, mine, *reached)
    await _save_under(ctx, branch, commits, reached[0])
    _BEFORE.pop(ctx.operation.id, None)
    result: dict[str, Any] = {
        "branch": branch,
        "sha": sha,
        "url": f"{url}/tree/{_ref(branch)}",
        "commits": commits,
        "before": before,
        "boundaries": bounds,
        "base": base,
    }
    if moved is not None:
        result["head_repo_id"] = moved  # the repository the branch moved in, device-only (`records.DEVICE_ONLY`)
        if kept:
            result["head_repo_id_kept"] = True  # from the response cache, device-only as well
    return result if forked is None else {**result, "fork": forked, "fork_of": str(ctx.params["repo"])}


async def _save_under(
    ctx: OperationContext, branch: str, commits: Sequence[Mapping[str, Any]], ahead: Mapping[str, Sequence[str]] | None
) -> None:
    """The branch names what the pushed head was made on as well, maybe an unpushed commit of an earlier session of the
    task: the commits the push brought (`brought`) and every one the head reaches over all parents that the default
    branch does not (`_ahead`; also after a repeated attempt, which finds the branch moved and brings none)."""
    under = {str(item["sha"]) for item in commits} | set(ahead or ())
    async with store_session(ctx.context.pool) as conn:
        made = await _save(ctx, conn, branch, under)
    if made:
        gittree.saved(ctx.context)


async def _save(ctx: OperationContext, conn: AsyncConnection[Any], branch: str, commits: set[str]) -> list[str]:
    """The commits are saved for every session of the task here (`gittree.record_push_of_task`); the sessions that made
    one of them."""
    session, now = ctx.session, datetime.now(UTC)
    return await gittree.record_push_of_task(conn, session.task_id, branch, commits, wg_id=session.wg_id, at=now)


BOUNDARIES_MAX = 4
"""The boundary commits a push names at most (`boundaries`); more name none, so the head has no proof."""
AHEAD_MAX = 250
"""The commits GitHub's compare lists at most; a head further ahead of the default branch names no boundaries."""


async def boundaries(github: GitHubClient, repo: str, sha: str, mine: set[str] | frozenset[str]) -> list[str] | None:
    """The boundary commits of the head `sha` (`walked`)."""
    return (await walked(github, repo, sha, mine))[0]


async def walked(
    github: GitHubClient, repo: str, sha: str, mine: set[str] | frozenset[str]
) -> tuple[list[str] | None, str | None]:
    """The boundary commits of the head `sha` and the head of the default branch the walk passed over (`base`, None
    without boundaries). The hub counts the boundaries only while a kept answer of GitHub names that head contained in
    the default branch since the last doubt (`hub.core_default_answer`, ADR-695 addendum of 2026-12-30): a walk
    against a default branch that was then forced back or replaced proves nothing.

    The boundary commits (ADR-695, addendum of 2026-12-29; `agent_hub.automerge.heads`): of the
    commits reachable from `sha` over all parents and not contained in the repository's default branch (`_ahead`),
    those not made by the task (`mine`) that the head reaches through commits of the task alone, sorted. The hub proves
    the head when each of them is itself a proven head of a merge owner's task, so whatever the branch carries besides
    the default branch is the task's own work or proven work. None - no proof - when neither the Git protocol nor
    GitHub's compare answers in full, the head is more than `AHEAD_MAX` commits ahead, the head itself is not one of
    the task's own commits (it would name itself as its boundary, Review 1 of #4172 at 8cfe05ae), or more than
    `BOUNDARIES_MAX` remain."""
    return _bounds(sha, mine, *await _ahead(github, repo, sha))


def _bounds(
    sha: str, mine: set[str] | frozenset[str], ahead: Mapping[str, Sequence[str]] | None, base: str | None
) -> tuple[list[str] | None, str | None]:
    """`walked` over the commits `ahead` of the default branch's head `base` (`_ahead`)."""
    if ahead is None or base is None or len(ahead) > AHEAD_MAX:
        return None, None
    if sha in ahead and sha not in mine:
        return None, None  # a head the task did not make proves nothing, not even itself
    found_bounds: set[str] = set()
    seen: set[str] = set()
    todo = [sha]
    while todo:
        current = todo.pop()
        if current in seen or current not in ahead:
            continue  # contained in the default branch, or passed already
        seen.add(current)
        if current in mine:
            todo.extend(ahead[current])
        else:
            found_bounds.add(current)
    return (sorted(found_bounds), base) if len(found_bounds) <= BOUNDARIES_MAX else (None, None)


Ahead = tuple[Mapping[str, Sequence[str]] | None, str | None]


async def _ahead(github: GitHubClient, repo: str, sha: str) -> Ahead:
    """The commits `sha` reaches over all parents that the repository's default branch does not, each with its parents
    (`boundaries`), and the head of the default branch they were measured against. Over the Git protocol, which costs
    nothing of the REST quota (ADR-370 addendum of 2026-12-26): the default branch's head (`gitdata.resolve` of
    `HEAD`), then the commit graph (`gitdata.ahead`, complete or nothing; a commit it cannot place below the default
    branch counts as ahead, so it may name more than the compare, never fewer). Only where the protocol does not
    answer, GitHub's compare from the default branch over REST (`_compare`); None when that does not answer in full
    either."""
    try:
        default = await gitdata.resolve(github, repo, "HEAD")
        if default is not None:
            return await gitdata.ahead(github, repo, sha, default), default
    except (gitdata.Unavailable, GitHubError):
        pass
    return await _compare(github, repo, sha)


async def _compare(github: GitHubClient, repo: str, sha: str) -> Ahead:
    """`_ahead` from GitHub's compare of the default branch (`GET /repos/{r}`, `GET /repos/{r}/compare/{b}...{sha}`),
    the head of the default branch from the compare's `base_commit`; None when GitHub does not answer, names no such
    head, or lists fewer commits than are ahead (more than `AHEAD_MAX`)."""
    try:
        default = member(ops.obj((await github.request("GET", f"/repos/{repo}")).data), "default_branch")
        if not isinstance(default, str) or not default:
            return None, None
        answer = await github.request("GET", f"/repos/{repo}/compare/{quote(default, safe='')}...{sha}")
    except GitHubError:
        return None, None
    data = ops.obj(answer.data)
    listed_commits = data.get("commits")
    total = data.get("total_commits")
    base = member(data.get("base_commit"), "sha")
    if (
        not isinstance(listed_commits, list)
        or not isinstance(total, int)
        or total > min(len(listed_commits), AHEAD_MAX)
        or not isinstance(base, str)
        or ops.SHA_RE.fullmatch(base) is None
    ):
        return None, None
    found: dict[str, list[str]] = {}
    for item in listed_commits:
        commit, parents = member(item, "sha"), member(item, "parents")
        if not isinstance(commit, str) or not isinstance(parents, list):
            return None, None
        found[commit] = [str(member(parent, "sha")) for parent in parents]
    return found, base


_BEFORE: dict[str, str | None] = {}
"""Operation ID -> the head the branch was at when an attempt of the operation read it, other than the commit: the head
a later attempt names as `before` when it finds the branch at the commit already, because the earlier attempt moved it
and its answer was lost (`_before`). Kept in this process until the operation succeeds, at most `BEFORE_KEPT`."""
BEFORE_KEPT = 1000
"""The most operations `_BEFORE` keeps; the oldest goes first."""


def _before(operation: str, current: str | None, sha: str) -> str | None:
    """The head the branch was at before this push moved it (`before` of the result, ADR-695 addendum of 2026-12-29,
    `agent_runner.contexts.involvement.written`): `current` when the push moves or creates it (None: no branch yet);
    at the commit already, the head an earlier attempt of the same operation in this process read (`_BEFORE`), else
    the commit itself - the push moved nothing, so it names no head before."""
    if current != sha:
        _BEFORE.pop(operation, None)
        _BEFORE[operation] = current
        while len(_BEFORE) > BEFORE_KEPT:
            _BEFORE.pop(next(iter(_BEFORE)))
        return current
    return _BEFORE.get(operation, sha)


async def _set(github: GitHubClient, repo: str, branch: str, current: str | None, sha: str) -> None:
    """Create or move `branch` over REST: what a push did not do, or what it may have done although its answer did not
    come - then the same again changes nothing, and the refusal of a second creation is settled as a lost race."""
    if current is None:
        body: dict[str, Any] = {"ref": f"{gitsend.HEADS}{branch}", "sha": sha}
        await github.request("POST", f"/repos/{repo}/git/refs", body=body)
        return
    path = f"/repos/{repo}/git/refs/heads/{_ref(branch)}"
    await github.request("PATCH", path, body={"sha": sha, "force": False})


def member(value: object, name: str) -> object:
    """`value[name]` of an object, None for anything else: an odd answer after the branch moved never fails it."""
    return value.get(name) if isinstance(value, dict) else None


def verification(commit: object) -> dict[str, Any]:
    """`{verified, reason}` of a REST commit's `commit.verification` (FIX-03); a missing or odd answer is not verified
    (`reason` `unknown`)."""
    found = member(member(commit, "commit"), "verification")
    reason = member(found, "reason")
    if not isinstance(found, dict):
        found = {}
    return {
        "verified": found.get("verified") is True,
        "reason": reason if isinstance(reason, str) and REASON_RE.fullmatch(reason) else "unknown",
    }


async def brought(
    github: GitHubClient,
    repo: str,
    sha: str,
    old: str | None,
    mine: set[str] | frozenset[str],
    *,
    compared: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """GitHub's verification of every commit the push brought onto the branch (FIX-03), newest first: `sha` and its
    first parents back to the branch's old head (`old`), as long as they are commits of the task (`mine`), at most
    `MAX_BROUGHT`. Whether GitHub calls a signature valid is no Git data, only its REST API tells it: with the answer to
    the commit's creation, which this client keeps (`_created`), else once for all commits with the compare from `old`
    (`compared` when the push asked it already), and what that does not list with `GET /repos/{r}/commits/{sha}` (kept
    once read)."""
    out: list[dict[str, Any]] = []
    known = dict(compared or {})
    asked = bool(known) or old is None
    current: str | None = sha
    while current is not None and current != old and current in mine and len(out) < MAX_BROUGHT:
        found = known.get(current) or await _created(github, repo, current)
        if found is None and not asked:
            asked = True
            known.update(await _between(github, repo, str(old), current))
            found = known.get(current)
        if found is None:
            found = await _commit(github, repo, current)
        out.append({"sha": current, "verification": verification(found)})
        parents = found.get("parents")
        first = member(parents[0], "sha") if isinstance(parents, list) and parents else None
        current = first if isinstance(first, str) and ops.SHA_RE.fullmatch(first) else None
    return out


async def _between(github: GitHubClient, repo: str, old: str, sha: str) -> dict[str, Any]:
    """The commits GitHub's compare lists from `old` to `sha` (`listed`); none when it does not answer (`_commit`)."""
    try:
        answer = await github.request("GET", f"/repos/{repo}/compare/{old}...{sha}")
    except GitHubError:
        return {}
    return listed(answer.data) if isinstance(answer.data, dict) else {}


async def _commit(github: GitHubClient, repo: str, sha: str) -> dict[str, Any]:
    """The REST commit `sha`; `{}` when GitHub does not answer it: the branch has moved already, so a failed read
    never fails the operation - its verification is named `unknown` (not verified) instead."""
    try:
        answer = await github.request("GET", f"/repos/{repo}/commits/{sha}")
    except GitHubError:
        return {}
    return answer.data if isinstance(answer.data, dict) else {}


async def verified(github: GitHubClient, repo: str, sha: str) -> dict[str, Any]:
    """GitHub's `{verified, reason}` of one commit (`github.rebase`, FIX-03): from its answer to the commit's creation
    when this client made it (`_created`)."""
    return verification(await _created(github, repo, sha) or await _commit(github, repo, sha))


async def list_commits(ctx: OperationContext, github: GitHubClient) -> dict[str, Any]:
    """`github.list_commits` (FIX-03): every commit of a pull request with GitHub's verification, oldest first as GitHub
    lists them (`GET /repos/{r}/pulls/{n}/commits`, paginated). GitHub lists at most `MAX_PULL_COMMITS`; a list that
    long is flagged `truncated` (GitHub leaves the rest out without saying so)."""
    repo, number = str(ctx.params["repo"]), int(ctx.params["number"])
    items = await github.items(f"/repos/{repo}/pulls/{number}/commits")
    commits = [
        {"sha": ops.text(ops.obj(item).get("sha"), ops.SHA_RE), "verification": verification(item)}
        for item in items[:MAX_PULL_COMMITS]
    ]
    return {"commits": commits, "truncated": len(items) >= MAX_PULL_COMMITS}


execute_list_commits = ops.executor(list_commits)


_execute = ops.executor(push)


async def execute(ctx: OperationContext) -> dict[str, Any]:
    """The executor; a push that needs it (the pre-check's `workflows`, `workflows_between`, only for a company
    account's App) widens the App token's scope by `workflows` (ADR-681 section 2, `app.widened`)."""
    if ctx.data.get("workflows") is not True:
        return await _execute(ctx)
    with app.widened("workflows"):
        return await _execute(ctx)
