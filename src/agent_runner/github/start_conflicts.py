"""No branch and no pull request starts with merge conflicts (ADR-2039).

The incident of 2026-12-22: a session created a branch from the branch of an open pull request that already conflicted
with `develop`, and its new pull request into `develop` had all those conflicts from its first minute, with an empty
start commit as its only own change. CONTRIBUTING's "Branch from develop" did not prevent it, and the platform told
conflicts only of pull requests that existed (`watch`, `keeper`).

While the hub names the order `conflict_free_start` in the device state (the switch `conflict_free_start` of
`src/agent_hub/features.json`, `agent_hub.sessions.conflict_start`), two executors check the start before they write:

- `github.create_pull_request` (`pulls.create_pull_request`): after an open pull request of the same head and base was
  looked for (that one is still answered as before, `existing`), the head must merge into the current head of the
  given base without conflicts - the base the session names, also a base that is no default branch, and technically
  also another pull request's branch, which no text recommends (ADR-2039 section 5: stacked work still targets the base
  branch); for a head in the identity's fork the head commit is read in the fork.
- `github.create_branch` (`branches.create_branch`): a starting point that is not the current head of the repository's
  working branch - the first of the order's `working_branches` that exists, in the hub's order, today `develop` and
  then the default branch (`working_branch`) - must merge into that head without conflicts. A
  starting point that does - another branch or commit as well - stays allowed, and so does one without a common history
  with it (an orphan branch such as `gh-pages`, which is no work on the working branch). The operation does not know
  the base the branch's pull request will target, so the refusal sends a session whose pull request will target
  another base to a person (`human.question`, ADR-2039 section 3).

**The merge** is the one `github.merge_base` computes (as the conflict watch did until ADR-1316 P9a): the merge base of
the base tip and the head (`GET /compare/{tip}...{head}`; a head contained in the base tip, or the base tip contained
in the head, merges without conflicts and costs nothing more), the three trees (`merge_base.tree_files`),
`merge3.merge_entries` and the line merge of every file both sides changed (`merge_base.resolve`), reading only the
contents of those files
(`merge_base.fill`: the base's archive when many are missing, else `GET /git/blobs`; a fork head's own contents from the
fork); the task is named to `fill`, so a base archive it takes is recorded for the task's wipe (ADR-776 section 3).

**What counts** (ADR-2039 section 2, a decision of the task's main session): a conflict of a kind the platform's merge
judges like git - `content` (overlapping or adjacent changes of the same lines), `mode`, `type`, and `protected` for a
protected name's text line conflict, link, submodule or file against a directory - is a conflict. Neither `content`
nor `protected` is always git's verdict: a line conflict that comes only from regions the line merge does not trust
(lines matched only through blank or repeated lines, `merge3.untrusted_only`) counts as `ambiguous`, a protected name
whose conflict is a deletion against a change as `modify_delete`, one changed on both sides whose versions are not
all text `merge3` merges as `binary` (`_reclassified`). A conflict of a kind the merge cannot judge like git
(`UNJUDGED`) is none: `modify_delete` may be a rename git merges cleanly, as `merge3` detects no renames, `binary` is
also a text over `merge3.TEXT_LIMIT` or one that is not UTF-8, which git may merge line by line, and `ambiguous` may
be a merge `git merge-file` makes cleanly. When every listed conflict is of such a kind the answer is
`mergeability_unknown` (not retryable, `UNJUDGED_TEXT`, the files after the way out); when at least one judged
conflict is listed, the start is refused and the unjudgeable files are named with their kind. Conflicts only rename
detection shows (rename against rename, rename against add) are not seen (ADR-2039 section 6).

**Refused** with `head_conflicts_with_base` (not retryable): nothing is created; the message names the conflicting
files (`MAX_PATHS_NAMED`, then how many more) after the way out (`PULL_REFUSED`, `BRANCH_REFUSED`), and every branch
name it echoes is capped at `NAME_MAX` characters (`_cap`), so a message cut to its 1024 characters
(`failures.MESSAGE_MAX`) loses files, never the way out - also with names of the longest length a branch may have.

**Unknown is neither clean nor a conflict**: a read GitHub did not answer (`unreachable`, a server error) - of the
base tip, the head commit, the working branch or the merge itself (`reading`) - ends the attempt with
`mergeability_unknown`, retryable, so the pipeline retries the operation within its bounds (three more
attempts after 2, 8 and 30 seconds, `operations.pipeline`) and then answers it failed and retryable; nothing is created
before the check answered. A rate limit keeps its own handling (the pipeline holds the operation for GitHub's quota).
A ref GitHub answers missing (`404`) is no unknown state: a missing head or base of a pull request is `not_found`, as
GitHub's refusal of the `POST` would be, and a missing working branch makes the next of the hub's order the working
branch; when none of them exists, the operation fails `not_found` (`NO_WORKING_BRANCH`). A
merge the platform cannot compute - more file contents than `merge_base.MAX_BLOB_READS`, a tree GitHub lists only
truncated, or an archive of the base larger than the platform reads (`archives.ARCHIVE_LIMIT`, `snapshot.TooLarge`;
or content or entries over `archives.CONTENT_LIMITS`, `checkout.CONTENT_LIMITS` or the header guard, which
`tarsafe` refuses with `UnsafeArchive("size_exceeded")`) - is `mergeability_unknown` as well, not retryable (a
repetition would compute the same), with the way out to request it again later, or to start from the current head of
the base, which needs no merge check
(`TOO_LARGE_STEP`; for a branch only when its pull request will target the working branch, else a person,
`TOO_LARGE_BRANCH_STEP`). Any other archive refused as unsafe (`tarsafe.UnsafeArchive`) ends as `github.merge_base`
ends it: `upstream_error` for `archive_invalid`, the refusal's own code for `path_invalid`, with `ARCHIVE_REFUSED`.

**Not covered** (ADR-2039 section 6): a pull request opened with `gh pr create`, on GitHub's web page or by a local
agent outside the platform's operations, and a branch pushed by a local agent: none of them passes these executors.
A branch `github.push` creates (a commit to a new branch name, pushed; `push.py`, `commit._parent`) passes no start
check either - a declared gap, a decision of the task's main session, as a check there would widen the owner's E-93
exception; `github.create_pull_request` still refuses its pull request before one exists, which is the net.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from agent_runner import bulkio
from agent_runner.github import gitobj, merge3, merge_base, ops, snapshot, tarsafe
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.operations.rules import branch_valid

FIELD = "conflict_free_start"
"""The device state's field (`agent_hub.sessions.device_state`, `agent_hub.sessions.conflict_start`): while the hub's
switch `conflict_free_start` is on, `{"working_branches": [...]}` - the names of the working branch in the hub's order,
`DEFAULT_BRANCH` for the repository's default branch; null while it is off."""
WORKING_BRANCHES = "working_branches"
DEFAULT_BRANCH = ":default"
"""The entry of `working_branches` that names the repository's default branch (no branch name holds a colon)."""
_HELD: list[tuple[str, ...] | None] = [None]
"""The working branches of the newest device state's order: None before the first and for a state without the order
(a hub before ADR-2039, the switch off, or a value of another form): the executors then write as before, as the hub
ordered nothing else."""
NO_WORKING_BRANCH = (
    "None of the working branches the platform names ({names}) exists in {repo}, so whether the branch would start"
    " with merge conflicts cannot be told and nothing was created (ADR-2039). Tell the person; the platform's list of"
    " working branches is the hub's."
)
CONFLICTS = "head_conflicts_with_base"
UNKNOWN = "mergeability_unknown"
PULL_REFUSED = (
    "No pull request was opened: {head} does not merge into the current head of {base} ({tip}) without conflicts, and a"
    " pull request may never start with merge conflicts (ADR-2039). Next step: create a new branch from the current"
    " {base} (github.create_branch with from {base}), carry your own change over and open the pull request from it;"
    " stack only when your work is impossible without another pull request's unmerged code and that pull request is"
    " free of conflicts (mergeable freshly read true): branch from it, name it under Depends on and still open your"
    " pull request against the base branch. A back-merge that is refused this way needs a person: ask with"
    " human.question. Conflicting files ({count}): {paths}."
)
BRANCH_REFUSED = (
    "The branch {branch} was not created: its starting point {start} ({sha}) does not merge into the current head of"
    " {base} ({tip}) without conflicts, so work that starts there would start with merge conflicts (ADR-2039)."
    " Next step: when your pull request will target {base}, create the branch from its current head instead"
    " (github.create_branch with from {base}); when it will target another base, ask a person with human.question"
    " (this check knows only {base}, not your target). Stack on {start} only when your work is impossible without its"
    " unmerged code and its pull request is free of conflicts (mergeable freshly read true), name it under Depends on"
    " and still open your pull request against {base}. Conflicting files ({count}): {paths}."
)
UNKNOWN_TEXT = (
    "Nothing was created: the platform could not tell whether {head} merges into the current head of {base} without"
    " conflicts ({reason}), and an unknown answer counts neither as clean nor as a conflict (ADR-2039). {step}"
)
UNANSWERED = "GitHub did not answer a read of the merge"
UNANSWERED_STEP = "The platform tries again by itself; when it still fails, request the operation again later."
TOO_LARGE = (
    "the merge needs more file reads, a larger tree listing or a larger archive of the base than the platform reads"
)
ARCHIVE_REFUSED = "Nothing was created: the repository archive was refused, so the merge could not be computed."
TOO_LARGE_STEP = (
    "The platform does not retry it, as a repetition now computes the same: request it again later, or start a new"
    " branch from the current head of {base} (github.create_branch with from {base}), which needs no merge check, and"
    " carry your change over; or make the change smaller, or resolve the merge with {base} locally and push it, so"
    " less of the two sides differs."
)
"""The way out of a `mergeability_unknown` that is not retried, for `github.create_pull_request`."""
TOO_LARGE_BRANCH_STEP = (
    "The platform does not retry it, as a repetition now computes the same: request it again later, or, when your pull"
    " request will target {base}, create the branch from its current head (github.create_branch with from {base}),"
    " which needs no merge check, and carry your change over; when it will target another base, ask a person with"
    " human.question. Or make the change smaller, or resolve the merge with {base} locally and push it."
)
"""The same for `github.create_branch`, which knows only the working branch, not the branch's target (ADR-2039
section 3)."""
UNJUDGED = frozenset({"modify_delete", "binary", "ambiguous"})
"""The conflict kinds the platform's merge cannot judge like git (module docstring, "What counts"): `modify_delete` may
be a rename git merges cleanly (`merge3` detects no renames), and `binary` is also a text over `merge3.TEXT_LIMIT` or
one that is not UTF-8, which git may merge line by line, and `ambiguous` a line conflict only of regions the line merge
does not trust, which `git merge-file` may merge cleanly. A `protected` conflict of these shapes counts as these kinds
(`_reclassified`)."""
UNJUDGED_TEXT = (
    "Nothing was created: the platform could not tell whether {head} merges into the current head of {base} without"
    " conflicts - its merge lists only conflicts it cannot judge like git (a deletion against a change may be a rename;"
    " binary files, texts over 1 MiB or not UTF-8, and lines matched only through blank or repeated lines are not"
    " merged as git does), which count neither as clean nor as a conflict (ADR-2039). {step} Files it cannot judge"
    " ({count}): {paths}."
)


def _names(order: object) -> tuple[str, ...] | None:
    """The working branches of an order `{"working_branches": [...]}`: a list of at least one branch name or
    `DEFAULT_BRANCH`; None for anything else."""
    names = order.get(WORKING_BRANCHES) if isinstance(order, Mapping) else None
    if not isinstance(names, list) or not names:
        return None
    if not all(name == DEFAULT_BRANCH or branch_valid(name) for name in names):
        return None
    return tuple(str(name) for name in names)


def take(desired: Mapping[str, Any] | None) -> None:
    """Keep the order of the device state `desired` (None: no state, nothing changes); a state without the field, or
    with a value of another form, orders no check."""
    if desired is None:
        return
    _HELD[0] = _names(desired.get(FIELD))


def forget() -> None:
    """Back to no device state (tests, a restart)."""
    _HELD[0] = None


def order() -> tuple[str, ...] | None:
    """The working branches of the newest device state's order, read once by an operation (`ordered`); None for no
    order."""
    return _HELD[0]


def ordered() -> bool:
    """Whether the newest device state orders the check (module docstring)."""
    return _HELD[0] is not None


@dataclass(frozen=True)
class Start:
    """What a new branch or pull request starts from: `repo` holds the base `base_ref` (its tip `base_sha`) and the
    merge base; the head commit `head_sha` is read in `head_repo` (the identity's fork for a fork's head) and named in
    the compare as `head_label` (`<fork owner>:<branch>` for a fork's head, else the commit)."""

    repo: str
    base_ref: str
    base_sha: str
    head_sha: str
    head_name: str
    head_repo: str
    head_label: str
    for_branch: bool = False
    """True for `github.create_branch`: its way out after `mergeability_unknown` depends on the branch's target."""


def _paths(paths: list[str]) -> str:
    named = ", ".join(paths[: merge_base.MAX_PATHS_NAMED])
    more = len(paths) - merge_base.MAX_PATHS_NAMED
    return named + (f" and {more} more" if more > 0 else "")


def _short(sha: str) -> str:
    return sha[:12]


NAME_MAX = 32
"""The longest branch name a message echoes (`_cap`): with every name at this length the way out still ends well
before `failures.MESSAGE_MAX`, which cuts a longer message (module docstring, "Refused")."""


def _cap(name: str) -> str:
    """`name` as a message echoes it: at most `NAME_MAX` characters, a longer one cut with `...`."""
    return name if len(name) <= NAME_MAX else name[: NAME_MAX - 3] + "..."


def pull_refused(start: Start, paths: list[str]) -> OperationFailed:
    """`head_conflicts_with_base` of `github.create_pull_request`."""
    message = PULL_REFUSED.format(
        head=_cap(start.head_name),
        base=_cap(start.base_ref),
        tip=_short(start.base_sha),
        count=len(paths),
        paths=_paths(paths),
    )
    return OperationFailed(CONFLICTS, message=message)


def branch_refused(start: Start, branch: str, paths: list[str]) -> OperationFailed:
    """`head_conflicts_with_base` of `github.create_branch`."""
    message = BRANCH_REFUSED.format(
        branch=_cap(branch),
        start=_cap(start.head_name),
        sha=_short(start.head_sha),
        base=_cap(start.base_ref),
        tip=_short(start.base_sha),
        count=len(paths),
        paths=_paths(paths),
    )
    return OperationFailed(CONFLICTS, message=message)


def _step(base: str, *, branch: bool) -> str:
    """The way out of a `mergeability_unknown` that is not retried (`TOO_LARGE_STEP`, `TOO_LARGE_BRANCH_STEP`)."""
    return (TOO_LARGE_BRANCH_STEP if branch else TOO_LARGE_STEP).format(base=base)


def unknown(
    head: str, base: str, *, retryable: bool, retry_after: float | None = None, branch: bool = False
) -> OperationFailed:
    """`mergeability_unknown` of the head `head` against the base `base` (module docstring); `branch` for
    `github.create_branch`."""
    head, base = _cap(head), _cap(base)
    reason, step = (UNANSWERED, UNANSWERED_STEP) if retryable else (TOO_LARGE, _step(base, branch=branch))
    message = UNKNOWN_TEXT.format(head=head, base=base, reason=reason, step=step)
    return OperationFailed(UNKNOWN, retryable=retryable, retry_after=retry_after, message=message)


def _unknown(start: Start, *, retryable: bool, retry_after: float | None = None) -> OperationFailed:
    return unknown(
        start.head_name, start.base_ref, retryable=retryable, retry_after=retry_after, branch=start.for_branch
    )


@asynccontextmanager
async def reading(head: str, base: str) -> AsyncIterator[None]:
    """The reads of the check - the tips of base and head, the working branch, the merge: a read GitHub did not answer
    (`unreachable`, a server error) is `mergeability_unknown`, retryable (module docstring); a rate limit and every
    other refusal pass on unchanged (the quota hold, `not_found` of a missing ref, an access refusal)."""
    try:
        yield
    except GitHubError as error:
        if error.retryable and error.kind != "rate_limited":
            raise unknown(head, base, retryable=True, retry_after=error.retry_after) from None
        raise


async def tip(client: GitHubClient, repo: str, branch: str) -> str | None:
    """The head commit of `branch` in `repo`; None when the branch does not exist."""
    try:
        answer = await client.request("GET", f"/repos/{repo}/git/ref/heads/{quote(branch, safe='/')}")
    except GitHubError as error:
        if error.kind == "not_found":
            return None
        raise
    return ops.text(ops.obj(ops.obj(answer.data).get("object")).get("sha"), ops.SHA_RE)


async def _default(client: GitHubClient, repo: str) -> tuple[str, str]:
    """`(name, head commit)` of the repository's default branch; a name that is no branch name, or a default branch
    without a head, is an invalid answer of GitHub."""
    default = ops.obj((await client.request("GET", f"/repos/{repo}")).data).get("default_branch")
    if not branch_valid(default):
        raise ops.invalid()
    head = await tip(client, repo, str(default))
    if head is None:
        raise ops.invalid()
    return str(default), head


async def working_branch(client: GitHubClient, repo: str, names: tuple[str, ...]) -> tuple[str, str]:
    """`(name, head commit)` of the repository's working branch: the first of the hub's `working_branches` `names` (the
    order the operation read once, `order`) that exists, in the hub's order (`DEFAULT_BRANCH` the default branch); the
    device adds no name and no order of its own. `not_found` when none of them exists."""
    for name in names:
        if name == DEFAULT_BRANCH:
            return await _default(client, repo)
        head = await tip(client, repo, name)
        if head is not None:
            return name, head
    raise OperationFailed("not_found", message=NO_WORKING_BRANCH.format(names=", ".join(names), repo=repo))


async def _common(client: GitHubClient, start: Start) -> str | None:
    """The merge base of the base tip and the head; None without a common history.

    Both sides are percent-encoded in the path, as `tip` encodes a branch: a fork head's label `<owner>:<branch>` may
    hold `#` or `%` (`rules.branch_valid` allows them), and unencoded the client would cut the path at `#` or decode
    `%`, so GitHub would compare something else. GitHub answers a compare of refs it cannot relate with `404`, which
    counts as no common history. The base tip was always read just before (`tip`, `working_branch`), and so was the
    head - except a full SHA given as `from` of `github.create_branch`, which `resolve` takes as it is: there a `404`
    means GitHub knows no such commit, and GitHub refuses the ref with it as well, so nothing is created either way."""
    basehead = f"{quote(start.base_sha, safe='')}...{quote(start.head_label, safe=':/')}"
    try:
        answer = await client.request("GET", f"/repos/{start.repo}/compare/{basehead}")
    except GitHubError as error:
        if error.kind == "not_found":
            return None
        raise
    return ops.text(ops.obj(ops.obj(answer.data).get("merge_base_commit")).get("sha"), ops.SHA_RE)


async def _merged(ctx: OperationContext, client: GitHubClient, start: Start, common: str) -> dict[str, str]:
    """The conflicts of the merge of the base tip into the head with their kinds (module docstring, "The merge")."""
    fmt = gitobj.object_format(start.head_sha)
    o = await merge_base.tree_files(client, start.repo, common, fmt)
    b = await merge_base.tree_files(client, start.repo, start.base_sha, fmt)
    a = await merge_base.tree_files(client, start.head_repo, start.head_sha, fmt)
    plan = await bulkio.run(merge3.merge_entries, o, a, b)
    if not plan.content:
        return _reclassified(plan, plan.conflicts, o=o, a=a, b=b, texts=lambda _path: True, untrusted=set())
    base_side = {b[path][1] for path in plan.content} | {o[path][1] for path in plan.content if path in o}
    head_side = {a[path][1] for path in plan.content} - base_side
    task_id = getattr(ctx.session, "task_id", None)
    # one scratch per operation (`op-start-<operation ID>`): its contents are sealed with the task's key and removed at
    # once; the prefix keeps it apart from the operation's own scratch, and `snapshot.sweep` removes a forgotten one
    name = f"start-{ctx.operation.id}"
    scratch = await bulkio.run(snapshot.fresh, ctx.context, name, task_id)
    try:
        store = await bulkio.run(merge_base.Store, scratch / "blobs", set(), fmt)
        # the task is named, so a base archive it takes is recorded for its wipe (ADR-776 section 3)
        await merge_base.fill(
            ctx.context, client, start.repo, (start.base_sha,), wanted=base_side, store=store, task_id=task_id
        )
        await merge_base.fill(ctx.context, client, start.head_repo, (), wanted=head_side, store=store, task_id=task_id)
        labels = merge3.Labels(start.head_name, start.base_ref)

        def judged() -> dict[str, str]:
            outcome = merge_base.resolve(plan, o, a, b, store=store, labels=labels, untrusted=True)

            def texts(path: str) -> bool:  # every version a text `merge3` merges line by line
                shas = [entry[1] for entry in (a[path], b[path], o.get(path)) if entry is not None]
                return all(store.size(sha) <= merge3.TEXT_LIMIT and merge3.is_text(store.read(sha)) for sha in shas)

            return _reclassified(plan, outcome.conflicts, o=o, a=a, b=b, texts=texts, untrusted=outcome.untrusted)

        return await bulkio.run(judged)
    finally:
        await bulkio.run(snapshot.remove, ctx.context, name)


def _regular(entry: tuple[str, str] | None) -> bool:
    return entry is not None and entry[0] in gitobj.REGULAR_MODES


def _reclassified(
    plan: merge3.Plan,
    conflicts: Mapping[str, str],
    *,
    o: Mapping[str, tuple[str, str]],
    a: Mapping[str, tuple[str, str]],
    b: Mapping[str, tuple[str, str]],
    texts: Callable[[str], bool],
    untrusted: set[str],
) -> dict[str, str]:
    """The conflicts with every `protected` one named by what it is (module docstring, "What counts"): `merge3` and
    `merge_base.resolve` call a conflict of a protected name `protected` whatever its sides are. A regular file on only
    one of head and base, with a regular or no ancestor, is `modify_delete` (it may be a rename); a file both sides
    changed whose versions are not all text `merge3` merges is `binary`; a protected text line conflict, a link, a
    submodule and a file against a directory stay `protected`. A text line conflict that comes only from regions the
    line merge does not trust (`untrusted`, `merge3.untrusted_only`) is `ambiguous`, also of a protected name."""
    found = dict(conflicts)
    for path, kind in conflicts.items():
        if kind != "protected":
            continue
        if path in plan.content:
            found[path] = kind if texts(path) else "binary"
            continue
        ours, theirs, base = a.get(path), b.get(path), o.get(path)
        kept = ours if ours is not None else theirs
        simple = (ours is None or theirs is None) and _regular(kept) and (base is None or _regular(base))
        found[path] = "modify_delete" if simple else kind
    found.update(dict.fromkeys(untrusted, "ambiguous"))
    return found


def _judged(start: Start, conflicts: Mapping[str, str]) -> list[str]:
    """The conflicts that refuse the start (module docstring, "What counts"): none when the merge lists none;
    `mergeability_unknown` (not retryable) when every one is of a kind the platform's merge cannot judge like git
    (`UNJUDGED`); else every one, the unjudgeable ones marked with their kind."""
    if conflicts and all(kind in UNJUDGED for kind in conflicts.values()):
        paths = sorted(conflicts)
        message = UNJUDGED_TEXT.format(
            head=_cap(start.head_name),
            base=_cap(start.base_ref),
            step=_step(_cap(start.base_ref), branch=start.for_branch),
            count=len(paths),
            paths=_paths(paths),
        )
        raise OperationFailed(UNKNOWN, retryable=False, message=message)
    return [path if conflicts[path] not in UNJUDGED else f"{path} ({conflicts[path]})" for path in sorted(conflicts)]


async def conflicting_paths(ctx: OperationContext, client: GitHubClient, start: Start) -> list[str]:
    """The paths that conflict when the base tip is merged into the head; empty when they merge without conflicts or
    have no common history. `mergeability_unknown` when it cannot be told (module docstring)."""
    if start.head_sha == start.base_sha:
        return []
    try:
        async with reading(start.head_name, start.base_ref):
            common = await _common(client, start)
            if common is None or common in (start.base_sha, start.head_sha):
                return []
            conflicts = await _merged(ctx, client, start, common)
    except (merge_base.TooManyBlobs, snapshot.TooLarge):  # more contents, or a larger archive, than the platform reads
        raise _unknown(start, retryable=False) from None
    except tarsafe.UnsafeArchive as error:
        if error.code == "size_exceeded":  # content or entries over the limits: larger than the platform reads
            raise _unknown(start, retryable=False) from None
        # as `github.merge_base` maps a refused archive (`merge_base._merge`)
        code = "upstream_error" if error.code == "archive_invalid" else error.code
        raise OperationFailed(code, message=ARCHIVE_REFUSED) from None
    except OperationFailed as failed:
        if failed.code != "size_exceeded":
            raise
        raise _unknown(start, retryable=False) from None
    return _judged(start, conflicts)
