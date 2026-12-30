"""`github.rebase` (FIX-02; 03-api.md section 9, 05-runner.md section 12.1): the task's own branch of a fork replayed
onto a branch of the repository it was forked from, every new commit signed, the branch moved with a lease.

A task works on a pull request from its fork; `github.push` only fast-forwards and `github.merge_base` needs the
pull request's head in the base repository, so before this a task could not bring its branch up to date. The runner
never runs `git` (ADR-015): the rebase is made of the commits and trees it fetches over the Git protocol, the three-way
merge of `merge3` and one push of what is new (ADR-370 addendum of 2026-12-26): GitHub counts only the creation of each
commit. What the protocol does not answer goes over the Git Data API, as named below.

Pre-check (after the identity resolution of ADR-078):

1. the commit identity of `github.commit` (`commit.commit_identity`: committer and author = the acting identity,
   signed with a key of its GitHub account; without one refused, FIX-03);
2. `GET /repos/{repo}` with the right to push (`access.repository`); the repository must be a fork (`fork` true,
   else `merge_unsupported`) and `upstream`, when given, its parent (else `merge_unsupported`; default the parent);
   the parent must be on the workgroup's repository list when it is set (`repo_not_allowed`, ADR-054: the formal
   check sees only a given `upstream`, the parent is known only here);
3. the branch head (`push.head`; missing -> `not_found`) equals `expected_sha` when given
   (else `non_fast_forward`: the lease) and is a commit this task created (`github.commit` or an earlier
   `github.rebase`, `results.own_commits` - also one made on another device of the workgroup, as the hub registered
   it, so a session that moved devices keeps its own head; else `not_found`): only the task's own branch is rewritten;
4. the tip of `onto` in the upstream (`not_found` when missing), fixed for every attempt like the committer time, so a
   repeated attempt replays onto the same tip even when the upstream moved meanwhile.

Executor:

1. the merge base with the tip the pre-check fixed, whose history the upstream serves (`_compared`; else `GET
   /repos/{repo}/compare/{tip}...{head}`): the tip itself -> nothing to do (`up_to_date`); the commits after the merge
   base must form one line (one parent each, the first on the merge base) and be at most `MAX_COMMITS` (else
   `merge_unsupported`);
2. each commit in order: its tree merged onto the new line (`merge3.merge_entries`: ancestor = its parent's tree,
   ours = the new line's tree, theirs = its own tree); files changed on both sides merged line by line
   (`merge_lists.merge_text`, the versions fetched, else read with `GET /git/blobs/{sha}`, at most
   `MAX_BLOB_READS`; a generated list whose lines conflict by its rows, ADR-3037, at the time `when`); any
   conflict - a
   text conflict, a binary file changed on both sides, or a decision `merge3` lists (mode, modify/delete, type,
   protected) - stops the rebase with `conflicts_unresolved` naming the commit and up to 20 paths; **nothing is
   written or moved** then. A commit whose change the new line already holds is
   dropped (as `git rebase` drops it). When every commit is merged, the merged texts and the new trees of all of them
   go to GitHub with one push of a temporary ref (`_write`, `gitsend.held`), else each tree with `POST /git/trees` with
   the line's tree as `base_tree` and the merged texts inline (`commit.upload_tree`, ADR-809 section 2: one write
   whatever their number, built again from blobs when GitHub builds another tree; GitHub's SHA must equal the local one,
   `tree_mismatch`, before the commit is written); a company account's App writes a tree with an entry below
   `.github/workflows/` with `workflows: write` (`_writer`), as GitHub asks for it. Then each commit (`POST
   /git/commits`: the original message and author with its time, the committer identity at the time the pre-check
   fixed (`when`), signed like `github.commit` - so every attempt writes the same commits onto the same tip; a company
   account's GitHub App (`signing:"github"`, ADR-681 section 4) sends the message, tree and parent only, GitHub makes
   the bot author and committer, signs and times the commit; since GitHub's time makes every new commit another one,
   an attempt first reads the commits an earlier attempt wrote and moved the branch to (`written_before`: the branch's
   line back to the tip, by parent, tree and message) and takes those again, so a repeated attempt ends at the same
   head; the App's pre-check reads the upstream's tip with a read token of the upstream (`_upstream_tip`) and the
   executor moves the branch with `workflows: write` when the new line changes `.github/workflows/` against the old
   head or differs there from the default branch (`push.app_widens`));
3. no commit written (every change on the upstream already, or no commit of its own): the branch is **not** moved, the
   result names the old head (`up_to_date`), never the upstream tip; otherwise the lease: the branch is read again; at
   the new head already means an earlier attempt moved it and its answer was lost (success); it must else still be at
   the head the pre-check saw (else `non_fast_forward`); then the branch is moved from exactly that head
   (`gitsend.move`), else with GitHub's GraphQL mutation `updateRefs`, which names that head as well (`MOVE`). A refused
   move is settled like `github.push`: at the new head means an earlier attempt won, anything else is
   `non_fast_forward`. The workspace is not touched: its directory still holds the files from before the rebase, and the
   new head is no state of it (`gittree.stands_on`), so `github.commit` refuses the branch until a `github.checkout` of
   the new head, the step its refusal names (ADR-2032).

Result `{branch, onto, upstream, old_sha, new_sha, base_sha, commits, up_to_date, url, written?}` (`commits`: the
number of commits written again; `written`, when the branch was moved: GitHub's verification `{verified, reason}` of
each of them, newest first, FIX-03). This device's plain `result` column alone also keeps `head_repo_id`, GitHub's
immutable ID of the fork from the pre-check's `GET /repos/{repo}` (absent where it named none), with
`head_repo_id_kept` where the response cache gave it without asking GitHub (`ops.confirmed`; `records.DEVICE_ONLY`).
`github.rebase` has no `signing` parameter and its pre-check refuses an identity whose commits could not be signed
(`commit.commit_identity`), so every commit it writes is signed. The upstream's tip must be readable in the fork
(forks share their network's objects at GitHub); histories without a common commit are `not_found`, GitHub's answer
to their comparison.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Callable, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast
from urllib.parse import quote

from agent_runner import bulkio
from agent_runner.github import (
    access,
    app,
    commit,
    gitdata,
    gitobj,
    gitsend,
    identity,
    merge3,
    merge_base,
    merge_lists,
    objects,
    ops,
    push,
    reach,
    signing,
)
from agent_runner.github.client import GitHubClient, GitHubError, refused_here
from agent_runner.operations import checks, results
from agent_runner.operations.extensions import (
    CheckFailed,
    OperationContext,
    OperationFailed,
    PrecheckRequest,
    PrecheckResult,
)
from agent_runner.sync.runtime import SyncRuntime, runtime

MAX_COMMITS = 100
MAX_BLOB_READS = 1000
MAX_PATHS_NAMED = 20
NOT_FORK = "The repository is not a fork: github.rebase moves only the task's own branch of a fork."
OTHER_UPSTREAM = "The upstream is not the repository the fork was made from."
NO_BRANCH = "The branch does not exist."
NOT_OWN = "The branch head was not created by this task: only the task's own branch is rebased."
LEASE = "The branch moved since it was read (the lease does not hold): read it again and decide anew."
NO_ONTO = "The branch to rebase onto does not exist in the upstream."
NOT_LINEAR = "The branch holds merge commits or does not continue its merge base: it cannot be replayed."
TOO_MANY = f"The branch holds more than {MAX_COMMITS} commits after its merge base."
TOO_MANY_BLOBS = "The rebase needs more single file reads than allowed."
MOVE = (
    "mutation($repository: ID!, $name: GitRefname!, $before: GitObjectID!, $after: GitObjectID!) {"
    " updateRefs(input: {repositoryId: $repository,"
    " refUpdates: [{name: $name, beforeOid: $before, afterOid: $after, force: true}]}) { clientMutationId } }"
)
"""The move of a branch where GitHub takes no push (`_set`): `beforeOid` is the commit the branch must be at."""
NODE_RE = re.compile(r"^[A-Za-z0-9+/=_-]{1,200}$")
"""GitHub's node ID of a repository, by which GraphQL names it."""
AUTHOR = "A commit of the branch has an author line that cannot be written again."


def _ref(branch: str) -> str:
    return quote(branch, safe="/")


async def check(request: PrecheckRequest) -> PrecheckResult:
    params = request.params
    repo, branch = str(params["repo"]), str(params["branch"])
    attribution = await commit.commit_identity(request)
    async with access.client(request) as github:
        info = await access.repository(github, repo, write=True)
        parent = ops.obj(info.get("parent")).get("full_name") if info.get("fork") is True else None
        if not isinstance(parent, str):
            raise CheckFailed("merge_unsupported", message=NOT_FORK)
        upstream = str(params.get("upstream", parent))
        if upstream.lower() != parent.lower():
            raise CheckFailed("merge_unsupported", message=OTHER_UPSTREAM)
        if not request.settings.allows(parent):
            raise CheckFailed("repo_not_allowed", message=checks.NOT_ALLOWED)
        head = await push.head(github, repo, branch)
        tip = await _upstream_tip(request, github, parent, str(params["onto"]))
        url = ops.text(info.get("html_url"), ops.URL_RE)
        when = int(github.wall())
    if head is None:
        raise CheckFailed("not_found", message=NO_BRANCH)
    if params.get("expected_sha", head) != head:
        raise CheckFailed("non_fast_forward", message=LEASE)
    storage_key = cast(SyncRuntime, runtime(request.context)).storage_key
    session = request.session
    own = await results.own_commits(
        request.context,
        request.context.pool,
        session.task_id,
        wg_id=session.wg_id,
        storage_key=storage_key,
        needed=head,
    )
    if head not in own:
        raise CheckFailed("not_found", message=NOT_OWN)
    if tip is None:
        raise CheckFailed("not_found", message=NO_ONTO)
    # `when` and `tip`: the committer time and the upstream tip of every attempt, so a repeated attempt writes the
    # same commits (pre-check step 4, executor step 3); `repo_id`: the fork's GitHub ID, the result's
    data = {"head_sha": head, "upstream": parent, "html_url": url, "commit": attribution, "when": when, "tip": tip}
    if (named := ops.repo_id(info)) is not None:
        data = {**data, "repo_id": named, **({"repo_id_kept": True} if ops.kept_id(info) else {})}
    return PrecheckResult(data=data)


async def _upstream_tip(request: PrecheckRequest, github: GitHubClient, upstream: str, onto: str) -> str | None:
    """The tip of `onto` in the upstream (pre-check step 4; None when missing). A company account's App reads it with
    a token of its own for the upstream (`ops.on_repo`, read permissions; ADR-681 section 2): the operation's token is
    narrowed to the fork. An App not installed on the upstream reads it with the operation's own client, as before
    ADR-681 (forks share their network's objects, a public upstream answers anyone)."""
    if github.company_app is None:
        return await upstream_head(github, upstream, onto)
    reading = ops.on_repo(request.operation, upstream, ops.READ_REFS)
    try:
        async with ops.identity_client(request.context, reading, identity.current().data()) as reader:
            return await upstream_head(reader, upstream, onto)
    except app.NotInstalled:
        return await upstream_head(github, upstream, onto)


async def upstream_head(client: GitHubClient, upstream: str, onto: str) -> str | None:
    """`push.head` of `onto` in the upstream; a `403` is the upstream's refusal (`reach.forbidden` with the upstream:
    its owner, its installation and its next step), never one of the fork the operation names."""
    try:
        return await push.head(client, upstream, onto)
    except GitHubError as error:
        refused = reach.forbidden(client, upstream, error)
        if refused is not None:
            try:
                raise refused from None
            finally:  # no cycle with its traceback (`GitHubClient._ask`)
                del refused
        raise


async def _compared(
    github: GitHubClient, repo: str, upstream: str, tip: str, head: str
) -> tuple[str, list[dict[str, Any]]]:
    """The merge base of the upstream's `tip` and the branch's `head`, and the commits after it as one line (module
    docstring, executor step 1): from the commit graph, else from GitHub's comparison."""
    try:
        base = await gitdata.merge_base(github, repo, tip, head, source=upstream)
        if base is not None:
            return base, [] if base == tip else await _told_line(github, repo, base, head)
    except gitdata.Unavailable:
        pass
    compared = ops.obj((await github.request("GET", f"/repos/{repo}/compare/{tip}...{head}")).data)
    base = ops.text(ops.obj(compared.get("merge_base_commit")).get("sha"), ops.SHA_RE)
    return base, [] if compared.get("behind_by") == 0 else _line(compared, base)


async def _told_line(github: GitHubClient, repo: str, base: str, head: str) -> list[dict[str, Any]]:
    """`_line` from the commit objects themselves; `gitdata.Unavailable` when they do not come."""
    known = await gitdata.line(github, repo, head, MAX_COMMITS + 1)
    line: list[dict[str, Any]] = []
    current = head
    while current != base:
        if len(line) == MAX_COMMITS:
            raise OperationFailed("merge_unsupported", message=TOO_MANY)
        found = known.get(current)
        if found is None:
            raise gitdata.Unavailable
        if len(found.commit.parents) != 1:
            raise OperationFailed("merge_unsupported", message=NOT_LINEAR)
        [parent] = found.commit.parents
        author = signing.Person(*found.author).api()
        line.append({"sha": current, "parent": parent, "commit": {"message": found.message, "author": author}})
        current = parent
    return line[::-1]


def _message(told: Mapping[str, Any]) -> object:
    """The message of a commit as REST gives it, without the line ends at its end (`gitdata.Told`): every attempt writes
    the same commit whichever way it read the line."""
    message = told.get("message")
    return message.rstrip("\n") if isinstance(message, str) else message


def _line(data: Mapping[str, Any], base: str) -> list[dict[str, Any]]:
    """The commits after the merge base as one line (module docstring, executor step 1)."""
    items = data.get("commits")
    ahead = data.get("ahead_by")
    if not isinstance(items, list) or not isinstance(ahead, int) or isinstance(ahead, bool):
        raise ops.invalid()
    if ahead > MAX_COMMITS or len(items) != ahead:
        raise OperationFailed("merge_unsupported", message=TOO_MANY)
    previous = base
    line = []
    for item in items:
        found = ops.obj(item)
        parents = found.get("parents")
        if not isinstance(parents, list) or len(parents) != 1 or ops.obj(parents[0]).get("sha") != previous:
            raise OperationFailed("merge_unsupported", message=NOT_LINEAR)
        sha, told = ops.text(found.get("sha"), ops.SHA_RE), ops.obj(found.get("commit"))
        line.append({"sha": sha, "parent": previous, "commit": {**told, "message": _message(told)}})
        previous = sha
    return line


class _Reads:
    """The blob reads of one rebase, bounded by `MAX_BLOB_READS`; the texts it merged itself are in `texts`."""

    def __init__(self, github: GitHubClient, repo: str, upstream: str) -> None:
        self.github, self.repo, self.upstream, self.count = github, repo, upstream, 0
        self.texts: dict[str, bytes] = {}

    async def fetch(self, ours: Iterable[str], theirs: Iterable[str]) -> None:
        """Bring the versions of the new line (`ours`: the upstream's) and of the branch with uncounted fetches."""
        branch = set(theirs) - self.texts.keys()
        await objects.fetch(self.github, self.repo, set(ours) - self.texts.keys() - branch, source=self.upstream)
        await objects.fetch(self.github, self.repo, branch)

    async def blob(self, entry: tuple[str, str] | None) -> bytes | None:
        if entry is None:
            return None
        if entry[1] in self.texts:
            return self.texts[entry[1]]
        self.count += 1
        if self.count > MAX_BLOB_READS:
            raise OperationFailed("size_exceeded", message=TOO_MANY_BLOBS)
        return await merge_base.blob(self.github, self.repo, entry[1])


async def _merged(
    reads: _Reads,
    labels: merge3.Labels,
    o: merge_base.Files,
    a: merge_base.Files,
    b: merge_base.Files,
    *,
    fmt: str = gitobj.SHA1,
    now: datetime | None = None,
) -> tuple[merge_base.Files, list[str], dict[str, bytes]]:
    """The leaf entries of the replayed commit, the paths that conflict and the merged texts by their blob SHA in the
    repository's object format `fmt`; nothing is written here (`_write`). `now` is the time of a list's merge
    (`merge_lists.merge_text`)."""
    plan = merge3.merge_entries(o, a, b)
    conflicts = sorted(plan.conflicts)
    result = gitobj.Leaves(plan.result)
    result.bare = gitobj.standing(result, gitobj.merged_bare(o, a, b))
    texts: dict[str, bytes] = {}
    await reads.fetch(
        [a[path][1] for path in plan.content],
        [side[path][1] for path in plan.content for side in (o, b) if path in side],
    )
    for path in plan.content:
        base, ours, theirs = await reads.blob(o.get(path)), await reads.blob(a[path]), await reads.blob(b[path])
        assert ours is not None  # content paths are regular files on both sides
        assert theirs is not None
        if not (merge3.is_text(ours) and merge3.is_text(theirs) and (base is None or merge3.is_text(base))):
            conflicts.append(path)
            continue
        entries = o.get(path), a[path], b[path]
        rows = merge_base.one_mode(*entries)
        text, conflicted = merge_lists.merge_text(base, ours, theirs, labels, rows=rows, now=now)
        if conflicted:
            conflicts.append(path)
            continue
        sha = gitobj.blob_sha(text, fmt)
        texts[sha] = text
        result[path] = (merge_base.mode_of(*entries), sha)
    return result, sorted(set(conflicts)), texts


def _entries(old: merge_base.Files, new: merge_base.Files, fmt: str = gitobj.SHA1) -> list[dict[str, Any]]:
    kind = {gitobj.SUBMODULE_MODE: "commit"}
    entries: list[dict[str, Any]] = [
        {"path": path, "mode": old[path][0], "type": kind.get(old[path][0], "blob"), "sha": None}
        for path in sorted(old)
        if path not in new
    ]
    entries += [
        {"path": path, "mode": entry[0], "type": kind.get(entry[0], "blob"), "sha": entry[1]}
        for path, entry in sorted(new.items())
        if old.get(path) != entry
    ]
    return [*entries, *gitobj.bare_entries(old, new, gitobj.bare(new), fmt)]


def _author(found: Mapping[str, Any]) -> signing.Person:
    person = ops.obj(ops.obj(found).get("author"))
    name, email, date = person.get("name"), person.get("email"), person.get("date")
    if not isinstance(name, str) or not isinstance(email, str) or not isinstance(date, str):
        raise ops.invalid()
    try:
        when = int(datetime.fromisoformat(date).timestamp())
        author = signing.Person(name, email, when)
        author.line()
    except ValueError:
        raise OperationFailed("merge_unsupported", message=AUTHOR) from None
    return author


Written = Mapping[tuple[str, str, str], str]
"""Commits an earlier attempt of a company account's App wrote onto the branch: `(parent, tree, message)` -> SHA."""


async def written_before(
    github: GitHubClient, repo: str, branch: str, head: str, tip: str
) -> dict[tuple[str, str, str], str]:
    """The commits an earlier attempt of this rebase wrote and moved the branch to, when its answer was lost (module
    docstring, step 2): the branch's first-parent line from its head back to `tip`, at most `MAX_COMMITS`, keyed by
    parent, tree and message. Empty while the branch is still at `head` (or gone); a line of merge commits or a commit
    GitHub cannot read ends it."""
    found: dict[tuple[str, str, str], str] = {}
    current = await push.head(github, repo, branch)
    if current is None or current == head:
        return found
    try:
        told = await gitdata.line(github, repo, current, MAX_COMMITS)
    except gitdata.Unavailable:
        told = {}
    for _ in range(MAX_COMMITS):
        known = told.get(current)
        if known is not None:
            if len(known.commit.parents) != 1:
                break
            [parent] = known.commit.parents
            found[(parent, known.commit.tree, known.message)] = current
            if parent == tip:
                break
            current = parent
            continue
        try:
            data = ops.obj((await github.request("GET", f"/repos/{repo}/git/commits/{current}")).data)
        except GitHubError as error:
            if error.kind != "not_found":
                raise
            break
        parents, message = data.get("parents"), data.get("message")
        if not isinstance(parents, list) or len(parents) != 1 or not isinstance(message, str):
            break
        parent = ops.text(ops.obj(parents[0]).get("sha"), ops.SHA_RE)
        tree = ops.text(ops.obj(data.get("tree")).get("sha"), ops.SHA_RE)
        found[(parent, tree, message.rstrip("\n"))] = current
        if parent == tip:
            break
        current = parent
    return found


async def _replay(
    ctx: OperationContext,
    github: GitHubClient,
    item: Mapping[str, Any],
    *,
    parent: str,
    tree: str,
    before: Written | None = None,
) -> str:
    """The signed commit of one replayed commit on its tree `tree` (written before, `commit.upload_tree`); a company
    account's App takes the commit an earlier attempt wrote with the same parent, tree and message (`before`) instead
    of a new one."""
    repo = str(ctx.params["repo"])
    found = ctx.data["commit"]
    message = item["commit"].get("message")
    if not isinstance(message, str):
        raise ops.invalid()
    if found["signing"] == commit.GITHUB_SIGNS:  # an App: GitHub makes the bot author and committer and signs
        again = (before or {}).get((parent, tree, message))
        if again is not None:  # GitHub's time makes every new commit another one: an earlier attempt's is reused
            return again
        body: dict[str, Any] = {"message": message, "tree": tree, "parents": [parent]}
        return await _made(github, repo, body)
    author = _author(item["commit"])
    committer = signing.Person(found["committer"]["name"], found["committer"]["email"], int(ctx.data["when"]))
    body = {
        "message": message,
        "tree": tree,
        "parents": [parent],
        "author": author.api(),
        "committer": committer.api(),
    }
    if found["signing"] == "key":
        seed = await commit.signing_seed(ctx, found["signer"], found.get("account"))
        body["signature"] = signing.sign(seed, signing.commit_text(tree, [parent], author, committer, message))
    return await _made(github, repo, body)


async def _made(github: GitHubClient, repo: str, body: Mapping[str, Any]) -> str:
    """The commit GitHub makes of `body`; its answer is kept (`commit.keep_made`), so its verification is not read."""
    answer = await github.request("POST", f"/repos/{repo}/git/commits", body=body)
    sha = ops.text(ops.obj(answer.data).get("sha"), ops.SHA_RE)
    await commit.keep_made(github, repo, sha, answer.data)
    return sha


def _conflict_message(sha: str, onto: str, paths: list[str]) -> str:
    named = ", ".join(paths[:MAX_PATHS_NAMED])
    more = f" and {len(paths) - MAX_PATHS_NAMED} more" if len(paths) > MAX_PATHS_NAMED else ""
    return (
        f"Commit {sha[:12]} conflicts with {onto} in: {named}{more}. Nothing was moved; resolve the conflict in the"
        " workspace, commit and push it, then rebase again."
    )


async def _move(ctx: OperationContext, github: GitHubClient, *, branch: str, head: str, current: str) -> None:
    """The forced move of the branch from `head` to `current` (executor step 3), settled like `github.push`; a company
    account's App moves it with `workflows: write` when the new line changes `.github/workflows/` or differs there from
    the default branch (`push.app_widens`, ADR-681 section 2)."""
    repo = str(ctx.params["repo"])
    try:
        if await push.app_widens(github, repo, head, current):
            async with ops.widened_client(ctx.context, ctx.operation, ctx.data, "workflows") as wide:
                await _set(wide, repo, branch, head, current, log=ctx.env.log)
        else:
            await _set(github, repo, branch, head, current, log=ctx.env.log)
    except GitHubError as error:
        if refused_here(error) or error.kind not in ("unprocessable", "conflict"):
            raise
        found = await push.head(github, repo, branch)
        if found == head:  # nothing moved: GitHub refuses for another reason, a rule of the branch
            raise
        if found != current:
            raise OperationFailed("non_fast_forward", message=LEASE) from None


async def _set(
    github: GitHubClient, repo: str, branch: str, head: str, current: str, *, log: Callable[[str], None]
) -> None:
    """Move `branch` from exactly `head` to `current`: with a push (`gitsend.move`), else with GitHub's `updateRefs`
    (`MOVE`). Both name `head`, and GitHub compares it as it moves the branch, so a commit somebody else pushed
    meanwhile is never overwritten: the move is refused (ADR-370). The forced update of REST names no such commit and is
    not used."""
    if await gitsend.move(github, repo, branch, head, current, log=log):
        return
    found = await push.head(github, repo, branch)
    if found == current:  # the push arrived although its answer did not
        return
    if found != head:
        raise OperationFailed("non_fast_forward", message=LEASE)
    node = ops.text(ops.obj((await github.request("GET", f"/repos/{repo}")).data).get("node_id"), NODE_RE)
    ref = f"{gitsend.HEADS}{branch}"
    done = await github.graphql(MOVE, {"repository": node, "name": ref, "before": head, "after": current})
    if not isinstance(done.get("updateRefs"), dict):  # no error, but no move either: the branch itself tells (`_move`)
        raise GitHubError("unprocessable", status=200)


@dataclass(frozen=True)
class _Step:
    """One commit to write again (`_plan`): its `entries` against the tree `base` of the new line give the tree `tree`,
    whose merged texts are `texts`."""

    item: Mapping[str, Any]
    base: str
    entries: list[dict[str, Any]]
    texts: Mapping[str, bytes]
    tree: str


async def _plan(
    github: GitHubClient,
    repo: str,
    line: Sequence[Mapping[str, Any]],
    *,
    upstream: str,
    tip: str,
    labels: merge3.Labels,
    now: datetime,
) -> tuple[list[_Step], list[tuple[str, bytes]]]:
    """The commits of `line` merged one after the other onto `tip` (module docstring, executor step 2), and the objects
    of their trees GitHub does not hold: the merged texts and the new trees. `now` is the time of every attempt, so
    each merges a generated list to the same bytes (`merge_lists.merge_text`)."""
    fmt = gitobj.object_format(tip)  # the repository's format: every commit read below must have it
    await gitdata.listings(github, repo, [tip], source=upstream)
    await gitdata.listings(github, repo, {sha for item in line for sha in (item["parent"], item["sha"])})
    # the tip's tree and its files from one listing (`merge_base.commit_tree`; `tree_files` gets it from the cache)
    tree = await merge_base.commit_tree(github, repo, tip, fmt)
    files = await merge_base.tree_files(github, repo, tip, fmt)
    reads = _Reads(github, repo, upstream)
    held = set((await bulkio.run(gitobj.trees, files, fmt, gitobj.bare(files))).values())
    steps: list[_Step] = []
    new: dict[str, bytes] = {}
    for item in line:
        ancestor = await merge_base.tree_files(github, repo, item["parent"], fmt)
        theirs = await merge_base.tree_files(github, repo, item["sha"], fmt)
        merged, conflicts, texts = await _merged(reads, labels, ancestor, files, theirs, fmt=fmt, now=now)
        if conflicts:
            raise OperationFailed(
                "conflicts_unresolved", message=_conflict_message(item["sha"], labels.head, conflicts)
            )
        entries = _entries(files, merged, fmt)
        if not entries:
            continue  # its change is on the new base already (as git rebase drops it)
        reads.texts.update(texts)
        made = await bulkio.run(gitobj.tree_objects, merged, fmt, gitobj.bare(merged))
        new.update({sha: content for sha, content in made.values() if sha not in held})
        steps.append(_Step(item, tree, entries, texts, made[""][0]))
        tree, files = made[""][0], merged
    return steps, [*(("blob", text) for text in reads.texts.values()), *(("tree", content) for content in new.values())]


def _root(steps: Sequence[_Step], fmt: str) -> tuple[str, list[tuple[str, bytes]]]:
    """One tree that holds the tree of every step, so one temporary ref holds them all (`gitsend.held`), and its
    content when it is a tree of its own."""
    if len(steps) == 1:
        return steps[0].tree, []
    content = gitobj.tree_content([(gitobj.TREE_MODE, f"{index}", step.tree) for index, step in enumerate(steps)], fmt)
    return gitobj.object_sha("tree", content, fmt), [("tree", content)]


async def _write(
    ctx: OperationContext,
    github: GitHubClient,
    steps: Sequence[_Step],
    brought: Sequence[tuple[str, bytes]],
    *,
    tip: str,
    before: Written,
) -> list[str]:
    """The commits of `steps` on `tip`, in order (module docstring, executor step 2): their trees and texts come with
    one push (`gitsend.held`), each commit with the one request GitHub signs or checks it at. What a push did not bring
    is written over REST (`_upload`)."""
    repo, fmt = str(ctx.params["repo"]), gitobj.object_format(tip)
    root, more = _root(steps, fmt)
    written: list[str] = []
    paths = [str(entry["path"]) for step in steps for entry in step.entries]
    async with (
        _writer(ctx, github, paths) as writer,
        gitsend.held(writer, repo, root, [*brought, *more], [tip] if len(steps) == 1 else []) as failed,
    ):
        seen, until = failed is None, gitsend.clock() + gitsend.HELD_S
        for step in steps:
            parent = written[-1] if written else tip
            if seen and gitsend.clock() < until:
                try:
                    written.append(await _replay(ctx, github, step.item, parent=parent, tree=step.tree, before=before))
                    continue
                except GitHubError as error:  # GitHub may not see the trees: write them over REST and ask once more
                    if refused_here(error) or error.kind not in ("unprocessable", "not_found"):
                        raise
                    seen = False
            await _upload(writer, repo, step)
            written.append(await _replay(ctx, github, step.item, parent=parent, tree=step.tree, before=before))
    return written


@asynccontextmanager
async def _writer(ctx: OperationContext, github: GitHubClient, paths: Iterable[str]) -> AsyncIterator[GitHubClient]:
    """The client the trees are written with: a company account's App writes a tree with an entry below
    `.github/workflows/` with `workflows: write` (`app.touches_workflows`, `ops.widened_client`, ADR-681 section 2),
    which GitHub asks for such a tree; every other tree goes with the operation's token."""
    if github.company_app is None or not app.touches_workflows(paths):
        yield github
        return
    async with ops.widened_client(ctx.context, ctx.operation, ctx.data, "workflows") as wide:
        yield wide


async def _upload(github: GitHubClient, repo: str, step: _Step) -> None:
    """The tree of one commit over REST (`commit.upload_tree`): the merged texts go inline into it, one write whatever
    their number (ADR-809 section 2)."""

    async def read(sha: str) -> bytes:
        return step.texts[sha]

    if not await commit.upload_tree(
        github, repo, step.base, step.entries, new=step.texts, read=read, tree_sha=step.tree
    ):
        raise OperationFailed("tree_mismatch", message="GitHub built another tree than the rebase.")


async def rebase(ctx: OperationContext, github: GitHubClient) -> dict[str, Any]:
    params, data = ctx.params, ctx.data
    repo, branch, onto = str(params["repo"]), str(params["branch"]), str(params["onto"])
    upstream, head = str(data["upstream"]), ops.text(data["head_sha"], ops.SHA_RE)
    url = f"{ops.text(data['html_url'], ops.URL_RE)}/tree/{_ref(branch)}"
    tip = ops.text(data["tip"], ops.SHA_RE)
    result: dict[str, Any] = {
        "branch": branch,
        "onto": onto,
        "upstream": upstream,
        "old_sha": head,
        "base_sha": tip,
        "url": url,
    }
    if (moved := ops.repo_id({"id": data.get("repo_id")})) is not None:
        result["head_repo_id"] = moved  # the fork it rewrites, device-only (`records.DEVICE_ONLY`)
        if data.get("repo_id_kept") is True:
            result["head_repo_id_kept"] = True  # from the response cache, device-only as well
    _base, line = await _compared(github, repo, upstream, tip, head)
    labels = merge3.Labels(head=onto, base=branch)
    steps: list[_Step] = []
    brought: list[tuple[str, bytes]] = []
    if line:
        now = datetime.fromtimestamp(data["when"], UTC)
        steps, brought = await _plan(github, repo, line, upstream=upstream, tip=tip, labels=labels, now=now)
    written: list[str] = []
    if steps:
        app_signs = data["commit"]["signing"] == commit.GITHUB_SIGNS
        before = await written_before(github, repo, branch, head, tip) if app_signs else {}
        written = await _write(ctx, github, steps, brought, tip=tip, before=before)
    if not written:
        # nothing to do, or every change is on the upstream already: the branch is not moved, never onto a commit the
        # task did not write
        return {**result, "new_sha": head, "commits": 0, "up_to_date": True}
    current = written[-1]
    found = await push.head(github, repo, branch)
    if found != current:
        # else an earlier attempt moved the branch and its answer was lost: the same commits (fixed time,
        # deterministic signature), so the branch is where this attempt would move it
        if found != head:
            raise OperationFailed("non_fast_forward", message=LEASE)
        await _move(ctx, github, branch=branch, head=head, current=current)
    # FIX-03: GitHub's verification of every commit written, newest first, as `github.push` names it
    checked = [{"sha": sha, "verification": await push.verified(github, repo, sha)} for sha in reversed(written)]
    return {**result, "new_sha": current, "commits": len(written), "up_to_date": False, "written": checked}


execute = ops.executor(rebase)
