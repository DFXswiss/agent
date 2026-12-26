"""`github.push` (05-runner.md section 12.1, 03-api.md section 9, ADR-015): a fast-forward ref update to a commit of an
earlier `github.commit` of the task (the formal checks ensure that), never forced.

Pre-check: `GET /repos/{r}` (access); its `html_url` is kept for the result URL. With a company account's GitHub App
(ADR-681 section 2) it also notes `workflows` when the push brings a change below `.github/workflows/` or its commit
holds a file there that differs from the default branch's (`_workflows`): only then the executor's installation token
asks for `workflows: write`.

Executor: `GET /repos/{r}/git/ref/heads/{branch}`:

- missing -> `POST /repos/{r}/git/refs {ref: refs/heads/<branch>, sha}`;
- already at the commit -> nothing to change (`identical`);
- otherwise `GET /repos/{r}/compare/{head}...{sha}`: `ahead` -> `PATCH /repos/{r}/git/refs/heads/{branch}
  {sha, force: false}`, `identical` -> nothing to change; `behind`, `diverged` or no common history (`404`) ->
  `non_fast_forward`.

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
result names it (`fork`). A merge commit made in the repository itself never goes to a fork (`_merge_here`, #2596): the
pre-check runs once more with the identity that writes the repository, else it is `repo_read_only`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any, cast
from urllib.parse import quote

from agent_runner import bulkio
from agent_runner.contexts import gittree
from agent_runner.github import access, app, fork, identity, merge_base, merge_prep, objects, ops
from agent_runner.github.client import GitHubClient, GitHubError, refused_here
from agent_runner.operations import results
from agent_runner.operations.extensions import OperationContext, OperationFailed, PrecheckRequest, PrecheckResult
from agent_runner.orgs.db import session as store_session
from agent_runner.sync.runtime import SyncRuntime, runtime

NOT_FAST_FORWARD = "The branch is not an ancestor of the commit."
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
        info, routed = await access.writable(
            github, repo, first=lambda found: _merge_here(request, github, repo, found)
        )
        url = ops.text(info.get("html_url"), ops.URL_RE)
        workflows = github.company_app is not None and await _workflows(github, repo, request.params, info)
    data: dict[str, Any] = {"html_url": url} if routed is None else {"html_url": url, "fork": routed}
    return PrecheckResult(data={**data, "workflows": True} if workflows else data)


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
    for it): `GET /repos/{r}/compare/{base}...{sha}` from the branch's head, or the default branch for a new branch, and
    the workflow files of the commit against the default branch's (`workflows_between`)."""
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

    - it brings a change below `.github/workflows/` (`GET /repos/{r}/compare/{base}...{target}`);
    - `target` holds a file there that the default branch (`default`) does not hold with the same content
      (`_beyond_default`), also when the move itself changes none: the branch is behind a workflow change of the
      default branch.

    No base, a compare GitHub cannot answer, or one that lists `MAX_COMPARE_FILES` files (GitHub leaves the rest out)
    counts as a change; a transient failure or a refused token is passed on. Every write of a ref by a company account's
    App decides its widening with it (`github.push`, `github.create_branch`, `github.rebase`). The compare is not asked
    when `target` follows `base` by commits this client made and keeps the listings of both (`_made`, ADR-370 addendum
    of 2026-12-26)."""
    if base is None:
        return True
    if await _made(github, repo, base, target) is not None:  # `target` follows `base`: both listings tell the change
        before, after = await _kept_entries(github, repo, base), await _kept_entries(github, repo, target)
        if before is not None and after is not None:  # with the mode: a file made executable is a change as well
            return before != after or await _beyond_default(github, repo, default, target)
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
    kept = await github.kept(f"/repos/{repo}/git/trees/{ref}", merge_base.LISTING_QUERY)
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
    try:
        answer = await github.request("GET", f"/repos/{repo}/git/ref/heads/{_ref(branch)}")
    except GitHubError as error:
        if error.kind == "not_found":
            return None
        raise
    return ops.text(ops.obj(ops.obj(answer.data).get("object")).get("sha"), ops.SHA_RE)


async def _settled(github: GitHubClient, repo: str, branch: str, sha: str) -> None:
    """After a refused write: success when the branch is at the commit now, `non_fast_forward` otherwise."""
    if await head(github, repo, branch) != sha:
        raise OperationFailed("non_fast_forward", message=NOT_FAST_FORWARD)


async def _made(github: GitHubClient, repo: str, old: str, sha: str) -> dict[str, Any] | None:
    """The commits from `sha` back to `old` over first parents, in the form `listed` gives them, when this client made
    every one of them: GitHub's answer to the creation of a commit (`commit.keep_made`) names its parents and its
    verification, which a comparison would only repeat (ADR-370 addendum of 2026-12-26). None when `old` is not
    reached that way or GitHub did not call a commit verified when it was made: the comparison is asked then."""
    found: dict[str, Any] = {}
    current: object = sha
    while isinstance(current, str) and current != old and current not in found and len(found) < MAX_BROUGHT:
        raw = await github.kept(objects.commit_path(repo, current), {})
        made = None if raw is None else json.loads(raw)
        parents = member(made, "parents")
        checked = member(made, "verification")
        if not isinstance(parents, list) or not parents or member(checked, "verified") is not True:
            return None
        found[current] = {"sha": current, "commit": {"verification": checked}, "parents": parents}
        current = member(parents[0], "sha")
    return found if current == old else None


async def _fast_forward(github: GitHubClient, repo: str, current: str, sha: str) -> tuple[bool, dict[str, Any]]:
    """Whether `sha` is ahead of `current` (False when they are identical), with the commits GitHub's compare lists
    between them by SHA (`listed`, for `brought`); `non_fast_forward` otherwise. Commits this client made itself need no
    comparison (`_made`)."""
    made = await _made(github, repo, current, sha)
    if made is not None:
        return True, made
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
    if isinstance(routed, dict):
        forked, url = await fork.ensure(github, repo, routed)
        repo = forked
    current = await head(github, repo, branch)
    compared: dict[str, Any] = {}  # the commits the fast-forward's compare lists, taken by `brought`
    try:
        if current is None:
            body: dict[str, Any] = {"ref": f"refs/heads/{branch}", "sha": sha}
            await github.request("POST", f"/repos/{repo}/git/refs", body=body)
        elif current != sha:
            ahead, compared = await _fast_forward(github, repo, current, sha)
            if ahead:
                body = {"sha": sha, "force": False}
                await github.request("PATCH", f"/repos/{repo}/git/refs/heads/{_ref(branch)}", body=body)
    except GitHubError as error:
        if refused_here(error) or error.kind not in ("unprocessable", "conflict"):
            raise
        await _settled(github, repo, branch, sha)
    async with store_session(ctx.context.pool) as conn:
        await merge_prep.pushed(conn, ctx.session.id, branch, sha)
        await gittree.record_push(conn, ctx.session.id, branch, sha)  # a base for checkpoints now (HOT-37)
    commits: list[dict[str, Any]] = []
    if current != sha:
        # every commit of the task the push brought, also those made on another device before the session moved
        operation = ctx.operation
        mine = await results.own_commits(
            ctx.context, ctx.context.pool, operation.task_id, wg_id=operation.wg_id, storage_key=ctx.env.storage_key
        )
        commits = await brought(github, repo, sha, current, mine, compared=compared)
    result = {"branch": branch, "sha": sha, "url": f"{url}/tree/{_ref(branch)}", "commits": commits}
    return result if forked is None else {**result, "fork": forked}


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
    `MAX_BROUGHT`. A commit the push's compare listed (`compared`, `listed`: the same commit object GitHub answers for
    its SHA, read seconds before in the same operation) is taken from it; every other one is read
    (`GET /repos/{r}/commits/{sha}`; an answer by SHA is answered from the response cache once read)."""
    out: list[dict[str, Any]] = []
    current: str | None = sha
    while current is not None and current != old and current in mine and len(out) < MAX_BROUGHT:
        found = (compared or {}).get(current) or await _commit(github, repo, current)
        out.append({"sha": current, "verification": verification(found)})
        parents = found.get("parents")
        first = member(parents[0], "sha") if isinstance(parents, list) and parents else None
        current = first if isinstance(first, str) and ops.SHA_RE.fullmatch(first) else None
    return out


async def _commit(github: GitHubClient, repo: str, sha: str) -> dict[str, Any]:
    """The REST commit `sha`; `{}` when GitHub does not answer it: the branch has moved already, so a failed read
    never fails the operation - its verification is named `unknown` (not verified) instead."""
    try:
        answer = await github.request("GET", f"/repos/{repo}/commits/{sha}")
    except GitHubError:
        return {}
    return answer.data if isinstance(answer.data, dict) else {}


async def verified(github: GitHubClient, repo: str, sha: str) -> dict[str, Any]:
    """GitHub's `{verified, reason}` of one commit (`github.rebase`, FIX-03)."""
    return verification(await _commit(github, repo, sha))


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
