"""A review stays valid at a head that only takes the base branch in (ADR-2930) or changes only CSV files (ADR-3588):
the hub proves it and carries the review record over, in every repository the same way.

A review record counts for the head it names. A merge into the base branch makes other open pull requests take it in,
and the rows of a measurement or a test run are a commit of their own; such a head changes nothing of the reviewed
change, and this module carries Review 1 and Review 2 over to it. This is the one definition for every repository: no
list, file or switch names one.

- **Due**: an open pull request whose newest review record of a run - the record of a review, never a carried one - has
  names another head, while the head has no comparison of that run yet. While the newest record of either run names a
  merge blocker, neither run is due, whichever was recorded first (`_OPEN`): taking the base branch in never clears a
  blocker. So each head is compared once per run, always with the head that was reviewed.
- **Only into the working branch** of the repository, the one its pull requests go to: what stands there went through
  its own reviews. Into any other branch nothing is due - else a pull request could take unreviewed commits in from a
  side branch it targets for a moment, and its reviews would count for them once it targets the working branch again.
  A release pull request is never due either.
  - `DUE`: a listed coordinated repository, by its rows of `hub.core_pull`; its working branch is the counting base
    (`derive.counting_base`, `ELIGIBLE`).
  - `DUE_OUTSIDE`: every other repository, by the rows of `hub.pull_record_pull` whose head a registration or the hub's
    own read named within `OUTSIDE_WINDOW`; its working branch is GitHub's default branch. A head only the read behind a
    verdict named (`records.outside.SEEN`) is not due before a registration or the hub's own read names it: no verdict
    makes the hub read GitHub (KONZEPT E-93, ADR-4405). The statement before ADR-4405 leaves it out by its window
    (`outside.ASIDE`).
    A row outside the core repositories names no base branch, so the comparison first reads the pull request
    (`Reads.pull`); it needs the hub's installation to reach the repository, no switch (`outside_on`). A repository
    listed for the overview only keeps its review comments and has no record to carry.
- **Judged** (`judge`), with the reader's read-only App, never in a request:
  1. from the new head back along the first parent to the reviewed head every commit is a merge of two parents whose
     second one is on the base branch (`other_branch`), or a commit of one parent that changed nothing but CSV files
     which are plain data files before and after it (`Reads.only_lists`, else `own_commit`), as both GitHub's answer
     for the commit and its comparison with the parent say; at most `MAX_STEPS` of
     both (`too_many`). A merge of the platform's conflict operation is such a commit, a rebase or a forced push is
     not. So whatever else differs between the two heads was done in a merge;
  2. each of these merges (`_merged`), the oldest first, leaves the own change as it was. Its two parents are compared
     as Git merged them: the own change of the first parent against the merge base of the two, and that of the merge
     against the merged commit, both from GitHub's comparison with that commit. They are the same
     (`agent_hub.pulls.own_change`) by their patches, their places, modes and contents, and where both sides changed a
     file near each other because it is their automatic merge (`patch`), or but for CSV files and for Markdown files
     that were in conflict in this very merge (`lists`). Another difference, a conflict resolved in any other file
     included, is `own_change`. So a conflict of one merge excuses nothing in another one, and an edit a later merge
     takes back counts. Two parents with more than one merge base prove nothing (`Reads.one_base`, `unreadable`): Git
     merges those first, into texts no commit holds. A Markdown file the merged commit no longer has was in conflict
     only when GitHub's comparison of the merge base with it names it removed (`Reads.removed`): a renamed one merges
     into its new name; a comparison GitHub may have cut (`MAX_FILES` files, a next page) proves nothing (`too_large`),
     nor does a file over `MAX_TEXT_BYTES` whose text it needs. Of a file over 1 MB GitHub names the blob only, which is
     read then. A Markdown file both sides still hold was in conflict only where Git's default merge ran: a
     `.gitattributes` that may name another one for it, such as `merge=union`, ends the exception
     (`Reads.by_default`). All merges and files of one comparison share the steps of `own_change.budget`; what is not
     told within them is not proved;
  3. the pull request never changed its base branch, and that branch was never rewritten under its name (a forced
     push, a deletion), by GitHub's own history of it (`retargeted`), read last: a review given while it went into a
     side branch, or while the base held commits a rewrite dropped since, read its change against that state only, so
     those commits would count as reviewed. No stored time tells which base a review read, so any such change ends it.
     It is read for another own change as well, and the comparison then keeps the tip of the unchanged base it read
     before that history (`kept_base`): the reduced review of a conflict resolution needs that commit
     (`agent_hub.coordinator.basehold`, ADR-3099). After a commit of the branch's own it keeps none, because that review
     reads merges alone.
- **Bound answers**: every answer has to name what it was asked for - a commit itself and its parents, a comparison its
  two ends, an entry its commit, a text its blob. One that names another commit, or two that contradict each other,
  prove nothing (`unreadable`).
- **Failed reads**: one the budget holds ends the pass (raised); any other one is tried again after `RETRY_SECONDS`, and
  a refusal GitHub repeats `TRIES` times is `unreadable`. A failure that may pass (`TRANSIENT`) is never recorded. A
  pull request outside the core repositories that GitHub names closed, at another head, as a release or into another
  branch than the default one is asked for again after `LATER_SECONDS`, and nothing is recorded (`Later`).
- **Kept** (`keep`), in one transaction that holds the pull request's row and only while the head and the base branch
  are still the compared ones and the head has no review record of the run itself: the comparison
  (`hub.pull_record_comparison`, SHAs and codes only, E-67) and, when it proved the review, the carried record
  (`records.store.carry_record`), which then decides as a review record does (`records.store.decide_review`, outside
  the core repositories `records.outside_light.mark`): Ready, the merge decision, the page, a device's question and the
  start of the light checks read it. A head that adds nothing to its base inherits none, by the comparison itself
  (`Reads.empty`) and by the reader's count (`agent_hub.pulls.unchanged`): it is kept as `own_change`. A review of
  the head itself counts instead of it (`records.lists.DECIDING`, `DECIDING_OUTSIDE`).
- **Pending** (`pending`): the runs of a head whose comparison is still to come; the coordinator gives no review job for
  them meanwhile (`coordinator.machine.Facts.comparing`).

`judge_due` and `judge_outside` run in the reader's pass on its loop and budget, each at most every `PASS_SECONDS` and
`PER_PASS` heads at a time, while the review records decide (switch `records_decide`): without them a comment decides,
and nothing is carried.
"""

from __future__ import annotations

import asyncio
import base64
import re
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, LiteralString
from urllib.parse import quote
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.features import RECORDS_DECIDE
from agent_hub.pulls import own_change
from agent_hub.pulls.derive import RELEASE_HEADS
from agent_hub.pulls.github_app import GitHubApp, GitHubAppError, RestAnswer
from agent_hub.pulls.unchanged import unchanged
from agent_hub.records import outside

OUTSIDE_WINDOW = timedelta(days=1)
"""How long after its head was named a pull request outside the core repositories is due (`DUE_OUTSIDE`)."""
OUTSIDE_MAX = 200
"""The most rows of `DUE_OUTSIDE`, the newest review first."""
PASS_SECONDS = 2.0
PER_PASS = 5
MAX_STEPS = 20
"""The commits between the reviewed head and the new one that are followed at most."""
MAX_FILES = 300
"""GitHub's comparison lists at most this many files: a list that long may be cut."""
MAX_TEXT_BYTES = 5 * 1024 * 1024
"""The largest file whose text is compared: in base64 its blob stays within `github_app.MAX_BODY_BYTES`."""
FILES_PER_QUERY = 50
"""The files one GraphQL query names at the four commits (`Reads.entries`)."""
RETRY_SECONDS = 30.0
LATER_SECONDS = 1800.0
TRIES = 3
TRANSIENT = frozenset({"unavailable", "timeout", "unreachable"})
HOLDING = frozenset({"throttled", "rate_limited"})
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
ON_BASE = frozenset({"behind", "identical"})
"""GitHub's `status` of the comparison of the base branch with a commit that is on it."""

PATCH, LISTS = "patch", "lists"
OWN_COMMIT, OTHER_BRANCH, TOO_MANY = "own_commit", "other_branch", "too_many"
OWN_CHANGE, TOO_LARGE, UNREADABLE, RETARGETED = "own_change", "too_large", "unreadable", "retargeted"

RETARGETS: LiteralString = (
    "query($owner: String!, $name: String!, $number: Int!) { rateLimit { remaining resetAt }"
    " repository(owner: $owner, name: $name) { pullRequest(number: $number) { timelineItems(first: 1,"
    " itemTypes: [BASE_REF_CHANGED_EVENT, AUTOMATIC_BASE_CHANGE_SUCCEEDED_EVENT, BASE_REF_FORCE_PUSHED_EVENT,"
    " BASE_REF_DELETED_EVENT]) { nodes { __typename } } } } }"
)
"""The first change of a pull request's base branch: another branch, by a person or by GitHub, or the same name with
another history (a forced push, a deletion), which can leave commits no review read in the pull request's own change."""

_NEWEST: LiteralString = (
    "SELECT DISTINCT ON (y.run) y.run, y.id, y.head_sha, y.blockers, y.at FROM hub.pull_record y WHERE {pull}"
    " AND y.kind = 'review' ORDER BY y.run, y.at DESC, y.id DESC"
)
_OPEN: LiteralString = "(SELECT n.*, bool_or(n.blockers > 0) OVER () AS blocked FROM (" + _NEWEST + ") n) x"
"""The newest review of each run (at most two rows), each with whether any of them names a merge blocker."""
_CLEAN: LiteralString = "NOT x.blocked"
_BLOCKED: LiteralString = "SELECT count(*) FROM (" + _NEWEST + ") n WHERE n.blockers > 0"
BLOCKED: LiteralString = _BLOCKED.replace("{pull}", "y.repo_id = %s AND y.number = %s")
BLOCKED_OUTSIDE: LiteralString = _BLOCKED.replace("{pull}", "y.pull_id = %s")
"""How many runs have a merge blocker in their newest record, asked again under the lock of `keep`."""
_UNCOMPARED: LiteralString = (
    " NOT EXISTS (SELECT 1 FROM hub.pull_record_comparison c WHERE {pull} AND c.head_sha = {head} AND c.run = x.run)"
)
ELIGIBLE: LiteralString = "p.state = 'open' AND NOT p.release AND p.counted"
"""A row `p` of `hub.core_pull` whose reviews can stay valid: open, no release, and into the repository's working branch
(`derive.counts`; module docstring, "Only into the working branch")."""
DUE: LiteralString = (
    "SELECT p.org_id, p.repo_id, r.full_name, p.number, p.base, p.head_sha, x.run, x.id, x.head_sha, false"
    " FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id CROSS JOIN LATERAL "
    + _OPEN.replace("{pull}", "y.repo_id = p.repo_id AND y.number = p.number")
    + " WHERE p.repo_id = ANY(%(repos)s) AND "
    + ELIGIBLE
    + " AND r.unlisted_at IS NULL AND r.coordinated AND "
    + _CLEAN
    + " AND x.head_sha <> p.head_sha AND"
    + _UNCOMPARED.replace("{pull}", "c.repo_id = p.repo_id AND c.number = p.number").replace("{head}", "p.head_sha")
    + " ORDER BY x.at DESC, p.number DESC, x.run"
)
"""The runs to compare (module docstring, "Due"), the newest review first: the records of each open pull request by
`pull_record_by_pull`, the comparison by its key."""
DUE_OUTSIDE: LiteralString = (
    "SELECT p.org_id, p.id, p.repo, p.number, '', p.head_sha, x.run, x.id, x.head_sha, true"
    " FROM hub.pull_record_pull p CROSS JOIN LATERAL "
    + _OPEN.replace("{pull}", "y.pull_id = p.id")
    + f" WHERE p.org_id = %(org)s AND {outside.HEAD_NAMED} > %(since)s AND p.state IS DISTINCT FROM 'merged'"
    f" AND NOT ({outside.ALONE})"
    " AND " + _CLEAN + " AND x.head_sha <> p.head_sha AND NOT EXISTS (SELECT 1 FROM hub.core_repo r"
    " WHERE r.org_id = p.org_id AND r.full_name = p.repo AND r.unlisted_at IS NULL) AND"
    + _UNCOMPARED.replace("{pull}", "c.pull_id = p.id").replace("{head}", "p.head_sha")
    + " ORDER BY x.at DESC, p.number DESC, x.run LIMIT %(limit)s"
)
"""The runs to compare outside the core repositories: the rows of the organization whose head a registration or the
hub's own read named since `since` (`outside.HEAD_NAMED`, index `pull_record_pull_head_named`), none whose head a
session's read alone names (`outside.ALONE`), their records by `pull_record_outside_by_pull`, the comparison by its
key."""
PENDING: LiteralString = (
    "SELECT x.run FROM hub.core_pull p CROSS JOIN LATERAL "
    + _OPEN.replace("{pull}", "y.repo_id = p.repo_id AND y.number = p.number")
    + " WHERE p.repo_id = %(repo)s AND p.number = %(number)s AND "
    + ELIGIBLE
    + " AND "
    + _CLEAN
    + " AND x.head_sha <> %(head)s AND"
    + _UNCOMPARED.replace("{pull}", "c.repo_id = p.repo_id AND c.number = p.number").replace("{head}", "%(head)s")
)
LOCK: LiteralString = (
    "SELECT p.head_sha, p.base, " + ELIGIBLE + ", " + unchanged("p") + " FROM hub.core_pull p"
    " WHERE p.repo_id = %s AND p.number = %s FOR NO KEY UPDATE"
)
"""The pull request's row, held to the end as `records.store.LOCK_PULL` (key `core_pull_repo_id_number_key`): its head,
its base, whether its reviews can still stay valid and whether the head adds nothing to its base
(`agent_hub.pulls.unchanged`)."""
LOCK_OUTSIDE: LiteralString = (
    "SELECT head_sha, '', true, coalesce(facts ->> 'no_change_yet' = 'true' AND facts ->> 'head_sha' = head_sha, false)"
    " FROM hub.pull_record_pull WHERE id = %s FOR NO KEY UPDATE"
)
"""`LOCK` outside the core repositories (primary key), where the row names no base; GitHub just named the pull request
open and into the default branch (`Reads.pull`)."""
INSERT: LiteralString = (
    "INSERT INTO hub.pull_record_comparison (org_id, repo_id, pull_id, number, head_sha, run, reviewed_head, record_id,"
    " proof, reason, old_base, new_base, kept_base, at) VALUES (%(org)s, %(repo)s, %(pull)s, %(number)s, %(head)s,"
    " %(run)s, %(reviewed)s, %(record)s, %(proof)s, %(reason)s, %(old_base)s, %(new_base)s, %(kept_base)s, %(at)s)"
    " ON CONFLICT DO NOTHING RETURNING run"
)


@dataclass(frozen=True)
class Due:
    """One run of one head to compare (a row of `DUE` or `DUE_OUTSIDE`). With `outside` `repo_id` is the row of
    `hub.pull_record_pull`, and `base` is empty until the pull request was read."""

    org: UUID
    repo_id: UUID
    repo: str
    number: int
    base: str
    head: str
    run: int
    record: UUID
    reviewed: str
    outside: bool = False

    @property
    def key(self) -> tuple[UUID, int, str, str]:
        """What a comparison depends on: two runs of the same reviewed head share it."""
        return self.repo_id, self.number, self.reviewed, self.head


@dataclass(frozen=True)
class Judged:
    """The answer of a comparison: `proof` (`PATCH` or `LISTS`) or the `reason` the review lapses, with the merge bases
    where they were read."""

    proof: str | None = None
    reason: str | None = None
    old_base: str | None = None
    new_base: str | None = None
    kept_base: str | None = None
    """The tip of the base branch the comparison read, where GitHub's history of the base, read after it, names no
    change."""


@dataclass(frozen=True)
class OwnChange:
    """The own change of a head: its merge base with a commit of the base branch and its files, as GitHub names them,
    and the number of commits the head is `ahead` of that commit by."""

    base: str
    files: tuple[own_change.File, ...]
    ahead: object = None


@dataclass(frozen=True)
class Merge:
    """A merge of the base branch: its first parent, the merged commit and the merge itself."""

    parent: str
    merged: str
    commit: str


class Unproven(Exception):
    """A read that proves nothing; `reason` is `TOO_LARGE` or `UNREADABLE`."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Later(Exception):
    """The pull request is not one to compare now (module docstring, "Failed reads"); nothing is recorded."""


def _file(item: object) -> own_change.File:
    """A file of GitHub's comparison."""
    found = item if isinstance(item, dict) else {}
    name, status, previous = (found.get(key) for key in ("filename", "status", "previous_filename"))
    if not isinstance(name, str) or not isinstance(status, str) or not isinstance(previous, str | None):
        raise Unproven(UNREADABLE)
    return own_change.File(name, status, previous, _patch(found))


def _patch(found: dict[str, Any]) -> str | None:
    """The patch of a file of GitHub's comparison, None without one and for one that does not hold every added and
    removed line the answer counts for the file: a cut patch says nothing of what follows."""
    patch = found.get("patch")
    if not isinstance(patch, str):
        return None
    signs = [line[:1] for line in patch.split("\n")]
    return patch if (signs.count("+"), signs.count("-")) == (found.get("additions"), found.get("deletions")) else None


def _files(found: object) -> tuple[own_change.File, ...]:
    """The files of GitHub's answer for a commit or a comparison."""
    if not isinstance(found, list):
        raise Unproven(UNREADABLE)
    return tuple(_file(item) for item in found)


def _sha(found: object) -> str | None:
    """The ID of a commit GitHub names in an answer, None for none."""
    sha = found.get("sha") if isinstance(found, dict) else None
    return sha if isinstance(sha, str) and SHA.fullmatch(sha) is not None else None


def _parents(data: object, sha: str) -> list[str]:
    """The parents of a commit in GitHub's answer for it, which has to name the commit `sha` itself: an answer for
    another one, or for none, proves nothing."""
    found = data.get("parents") if isinstance(data, dict) and data.get("sha") == sha else None
    shas = [_sha(item) for item in found] if isinstance(found, list) else [None]
    if None in shas:
        raise Unproven(UNREADABLE)
    return [str(value) for value in shas]


class Reads:
    """The reads of one comparison over the reader's App client."""

    def __init__(self, app: GitHubApp, item: Due) -> None:
        self.app = app
        self.item = item
        self.tip: str | None = None
        """The tip of the base branch, from the newest comparison with it that named one."""

    async def pull(self) -> str:
        """The base branch of a pull request outside the core repositories; `Later` when it is closed, has another head,
        comes from a branch of the release path or goes into another branch than the default one."""
        data = (await self.app.rest(f"/repos/{self.item.repo}/pulls/{self.item.number}", keep=False)).data
        head, base = (data.get(side) if isinstance(data, dict) else None for side in ("head", "base"))
        if not isinstance(head, dict) or not isinstance(base, dict):
            raise Unproven(UNREADABLE)
        name, branch, repo = base.get("ref"), head.get("ref"), base.get("repo")
        if not isinstance(name, str) or not name or not isinstance(branch, str):
            raise Unproven(UNREADABLE)
        default = repo.get("default_branch") if isinstance(repo, dict) else None
        if data.get("state") != "open" or head.get("sha") != self.item.head:
            raise Later
        if branch in RELEASE_HEADS or name != default:
            raise Later
        return name

    async def parents(self, sha: str) -> list[str]:
        """The parents of a commit, in their order."""
        return _parents((await self.app.rest(f"/repos/{self.item.repo}/git/commits/{sha}")).data, sha)

    async def only_lists(self, sha: str, parent: str) -> bool:
        """Whether a commit of one parent changed nothing but CSV files, each a plain data file wherever it is there: a
        change of its mode counts, also one a later commit takes back. GitHub's answer carries patches, so nothing of it
        is kept (E-67), and one it may have cut proves nothing. It has to be that of this commit and parent, and
        GitHub's comparison of the two has to name the same files: this list alone says that the review stays valid."""
        answer = await self.app.rest(f"/repos/{self.item.repo}/commits/{sha}", keep=False)
        if _parents(answer.data, sha) != [parent]:
            raise Unproven(UNREADABLE)
        files = own_change.plain(_files(answer.data.get("files")))
        if not all(own_change.is_list(file) for file in files):
            return False
        if answer.has_next or len(files) >= MAX_FILES:
            raise Unproven(TOO_LARGE)
        change = await self.own(sha, parent)
        named, compared = (
            {(file.name, file.status) for file in own} for own in (files, own_change.plain(change.files))
        )
        if change.base != parent or named != compared:
            raise Unproven(UNREADABLE)
        entries = await self.entries(files, (parent, sha))
        return all(own_change.data(entries[file.name]) for file in files)

    async def removed(self, name: str, old_base: str, new_base: str) -> bool:
        """Whether the base branch removed a file between the two merge bases, by GitHub's comparison of them; a file it
        names renamed or does not name is not proved removed."""
        found = await self.own(new_base, old_base)
        if found.base != old_base:
            raise Unproven(UNREADABLE)
        return any((file.name, file.status) == (name, "removed") for file in found.files)

    async def compare(self, sha: str, base: str) -> RestAnswer:
        """GitHub's comparison of a branch or a commit with a commit; it carries patches, so nothing of it is kept
        (E-67). It has to be that of these two: it names the base commit, and its last commit is `sha`, or without one
        the merge base is. Any other answer proves nothing."""
        path = f"/repos/{self.item.repo}/compare/{quote(base, safe='')}...{sha}"
        answer = await self.app.rest(path, keep=False)
        if not isinstance(answer.data, dict):
            raise Unproven(UNREADABLE)
        commits = answer.data.get("commits")
        if (
            not isinstance(commits, list)
            or _sha(commits[-1] if commits else answer.data.get("merge_base_commit")) != sha
        ):
            raise Unproven(UNREADABLE)
        if SHA.fullmatch(base) is not None and _sha(answer.data.get("base_commit")) != base:
            raise Unproven(UNREADABLE)
        return answer

    async def with_base(self, sha: str) -> dict[str, Any]:
        """GitHub's comparison of the base branch with a commit, which also names the tip of that branch."""
        data: dict[str, Any] = (await self.compare(sha, self.item.base)).data
        self.tip = _sha(data.get("base_commit")) or self.tip
        return data

    async def on_base(self, sha: str) -> bool:
        """Whether a commit is on the base branch."""
        found = await self.with_base(sha)
        if found.get("status") not in ON_BASE:
            return False
        if _sha(found.get("merge_base_commit")) != sha:
            raise Unproven(UNREADABLE)
        return True

    async def merge_base(self, sha: str) -> str:
        """The merge base of a commit with the base branch."""
        base = _sha((await self.with_base(sha)).get("merge_base_commit"))
        if base is None:
            raise Unproven(UNREADABLE)
        return base

    async def empty(self, sha: str) -> bool:
        """Whether a commit adds nothing to the base branch: GitHub's comparison of the two names no file."""
        return not _files((await self.with_base(sha)).get("files"))

    async def own(self, sha: str, merged: str) -> OwnChange:
        """The change of a commit against its merge base with the commit `merged`, whole or not at all."""
        answer = await self.compare(sha, merged)
        base, files = _sha(answer.data.get("merge_base_commit")), _files(answer.data.get("files"))
        if base is None:
            raise Unproven(UNREADABLE)
        if answer.has_next or len(files) >= MAX_FILES:
            raise Unproven(TOO_LARGE)
        return OwnChange(base, files, answer.data.get("ahead_by"))

    async def one_base(self, sha: str, change: OwnChange) -> bool:
        """Whether the merge base of an own change of the commit `sha` is the only one. GitHub names one alone; a commit
        both sides have beside it is one `sha` is ahead of that base by, but not of the merged commit."""
        found = (await self.compare(sha, change.base)).data
        ahead = found.get("ahead_by")
        return _sha(found.get("merge_base_commit")) == change.base and type(ahead) is int and ahead == change.ahead

    async def retargeted(self) -> bool:
        """Whether the base branch of the pull request was ever changed or rewritten (`RETARGETS`)."""
        owner, _, name = self.item.repo.partition("/")
        variables = {"owner": owner, "name": name, "number": self.item.number}
        found: Any = (await self.app.graphql(RETARGETS, variables)).data
        for key in ("repository", "pullRequest", "timelineItems", "nodes"):
            found = found.get(key) if isinstance(found, dict) else None
        if not isinstance(found, list):
            raise Unproven(UNREADABLE)
        return bool(found)

    async def entries(self, files: Sequence[own_change.File], places: tuple[str, ...]) -> dict[str, own_change.Entries]:
        """The mode and blob ID of each file at the two merge bases, under its earlier name, and at the two heads, or at
        the parent of a commit and at the commit (`FILES_PER_QUERY` files a query). A file is never asked for where its
        status says it is absent, so every asked one has to be there, but for one of the status `own_change.OPEN`. Every
        commit has to name itself in the answer."""
        found: dict[str, own_change.Entries] = {}
        for start in range(0, len(files), FILES_PER_QUERY):
            part = files[start : start + FILES_PER_QUERY]
            answer = await self.app.graphql(*_query(self.item.repo, part, places))
            repository = answer.data.get("repository")
            commits = [repository.get(f"c{at}") if isinstance(repository, dict) else None for at in range(len(places))]
            if [found.get("oid") if isinstance(found, dict) else None for found in commits] != list(places):
                raise Unproven(UNREADABLE)
            paths = {issue.path for issue in answer.issues if issue.type == "NOT_FOUND"}
            absent = {
                (at, index)
                for at in range(len(places))
                for index in range(len(part))
                if ("repository", f"c{at}", f"f{index}") in paths
            }
            for index, file in enumerate(part):
                found[file.name] = tuple(_entry(repository, at, index, file, absent) for at in range(len(places)))
        return found

    async def text(self, path: str, ref: str, entry: own_change.Entry | None) -> str | None:
        """The text of a file at a commit, None where its `entry` there says that it is absent; an empty file is there.
        GitHub has to answer with the blob of that entry: another one, or none, proves nothing."""
        if entry is None:
            return None
        address = f"/repos/{self.item.repo}/contents/{quote(path, safe='/')}"
        found = (await self.app.rest(address, {"ref": ref}, keep=False)).data
        if not isinstance(found, dict) or found.get("sha") != entry[1]:  # a directory is a list
            raise Unproven(UNREADABLE)
        if found.get("encoding") == "none":  # over 1 MB: this answer names the blob only
            return await self._blob(entry[1], found.get("size"))
        if found.get("encoding") != "base64" or not isinstance(found.get("content"), str):
            raise Unproven(TOO_LARGE)
        return _whole(found.get("content"), found.get("size"))

    async def by_default(
        self, files: Sequence[own_change.File], places: tuple[str, str, str, str], work: list[int]
    ) -> bool:
        """Whether Git merged each of the files with its default merge, as far as the commits tell: no `.gitattributes`
        for one of them (`own_change.attribute_files`) at the merge bases, the first parent or the merge can name
        another one (`own_change.merged_by_default`). An attribute file that is a link or a directory proves nothing."""
        names = dict.fromkeys(name for file in files for name in own_change.attribute_files(file))
        found = await self.entries([own_change.File(name, own_change.OPEN) for name in names], places)
        if not all(own_change.regular(entries) for entries in found.values()):
            return False
        texts: dict[str, dict[str, str]] = {}  # of each attribute file its texts by their blob
        for name, entries in found.items():
            held = texts[name] = {}
            for place, entry in zip(places, entries, strict=True):
                if entry is not None and entry[1] not in held:
                    held[entry[1]] = await self.text(name, place, entry) or ""
        for file in files:
            named = [text for name in own_change.attribute_files(file) for text in texts[name].values()]
            if not await asyncio.to_thread(own_change.merged_by_default, file, named, work):
                return False
        return True

    async def _blob(self, sha: str, size: object) -> str:
        """The text of the blob of a file over 1 MB, of at most `MAX_TEXT_BYTES`, of the size GitHub names for the
        file. Nothing of the answer is kept."""
        if type(size) is not int:
            raise Unproven(UNREADABLE)
        if size > MAX_TEXT_BYTES:
            raise Unproven(TOO_LARGE)
        found = (await self.app.rest(f"/repos/{self.item.repo}/git/blobs/{sha}", keep=False)).data
        if not isinstance(found, dict) or found.get("sha") != sha or found.get("encoding") != "base64":
            raise Unproven(UNREADABLE)
        return _whole(found.get("content"), size)


def _whole(content: object, size: object) -> str:
    """The text of a file GitHub answered in base64: whole, of the size it names for the file, else it proves
    nothing."""
    if not isinstance(content, str) or type(size) is not int:
        raise Unproven(UNREADABLE)
    try:
        data = base64.b64decode("".join(content.split()), validate=True)
        if len(data) != size:  # cut
            raise Unproven(UNREADABLE)
        return data.decode()
    except ValueError:  # no base64 or no UTF-8
        raise Unproven(UNREADABLE) from None


def _absent(file: own_change.File, at: int) -> bool:
    """Whether the status of a file says that it is absent at the merge bases (`at` 0 and 2) or the heads (1 and 3)."""
    return file.status == ("removed" if at % 2 else "added")


def _query(repo: str, files: Sequence[own_change.File], places: tuple[str, ...]) -> tuple[str, dict[str, str]]:
    """The GraphQL query of `Reads.entries`; every name and commit is a variable, never part of the text."""
    owner, _, name = repo.partition("/")
    variables = {"owner": owner, "name": name} | {f"c{at}": place for at, place in enumerate(places)}
    asked = ""
    for at in range(len(places)):
        fields = ""
        for index, file in enumerate(files):
            if not _absent(file, at):
                side = "h" if at % 2 else "b"
                variables[f"{side}{index}"] = file.name if at % 2 else file.base_name
                fields += f" f{index}: file(path: ${side}{index}) {{ mode oid }}"
        asked += f" c{at}: object(oid: $c{at}) {{ __typename oid{f' ... on Commit {{{fields} }}' if fields else ''} }}"
    kinds = {"c": "GitObjectID!"}
    declared = ", ".join(f"${key}: {kinds.get(key[0], 'String!')}" for key in variables if key not in ("owner", "name"))
    return (
        f"query($owner: String!, $name: String!, {declared}) {{ rateLimit {{ remaining resetAt }}"
        f" repository(owner: $owner, name: $name) {{{asked} }} }}",
        variables,
    )


def _entry(
    repository: object, at: int, index: int, file: own_change.File, absent: Collection[tuple[int, int]]
) -> own_change.Entry | None:
    """The entry of a file at one commit in the answer of `_query`, None where its status says it is absent. For a path
    a commit does not have GitHub answers null and names the error `NOT_FOUND` beside the rest."""
    if _absent(file, at):
        return None
    commit = repository.get(f"c{at}") if isinstance(repository, dict) else None
    found = commit.get(f"f{index}") if isinstance(commit, dict) else None
    if file.status == own_change.OPEN and found is None and (at, index) in absent:
        return None
    mode, oid = (found.get("mode"), found.get("oid")) if isinstance(found, dict) else (None, None)
    if not isinstance(mode, int) or not isinstance(oid, str) or SHA.fullmatch(oid) is None:
        raise Unproven(UNREADABLE)
    return f"{mode:o}", oid


async def _walk(reads: Reads) -> tuple[str | None, bool, list[Merge]]:
    """Why the commits from the new head back to the reviewed one are more than merges of the base branch and commits
    that change only CSV files, None when they are not (module docstring, "Judged", 1), whether there is such a commit
    of the branch's own, and the merges, the oldest first."""
    commit, own = reads.item.head, False
    merges: list[Merge] = []
    for _ in range(MAX_STEPS):
        if commit == reads.item.reviewed:
            return None, own, merges[::-1]
        parents = await reads.parents(commit)
        if len(parents) == 1:
            if not await reads.only_lists(commit, parents[0]):
                return OWN_COMMIT, True, []
            own = True
        elif len(parents) != 2:
            return OWN_COMMIT, True, []
        elif not await reads.on_base(parents[1]):
            return OTHER_BRANCH, own, []
        else:
            merges.append(Merge(parents[0], parents[1], commit))
        commit = parents[0]
    return None if commit == reads.item.reviewed else TOO_MANY, own, merges[::-1]


async def _resolved(
    reads: Reads,
    file: own_change.File,
    places: tuple[str, str, str, str],
    entries: own_change.Entries,
    work: list[int],
) -> str | None:
    """What proves that a file both sides changed is no change of the pull request's own (`own_change.resolved`), judged
    off the loop."""
    names = (file.base_name, file.name, file.base_name, file.name)
    texts = [await reads.text(*asked) for asked in zip(names, places, entries, strict=True)]
    proof = await asyncio.to_thread(own_change.resolved, file, texts, entries, work)
    if proof != own_change.CONFLICT or texts[0] is None or texts[2] is not None:
        return proof
    return proof if await reads.removed(file.base_name, places[0], places[2]) else None


async def _merged(reads: Reads, merge: Merge, work: list[int], *, strict: bool = False) -> tuple[str | None, str, str]:
    """What proves that one merge leaves the own change as it was (module docstring, "Judged", 2), `PATCH` or `LISTS`,
    None when nothing does, and the merge bases of its two sides. `work` is what the comparison of the two heads has
    left (`own_change.budget`). `strict` excuses no file (`automatic`): a CSV file both sides changed has to be their
    automatic merge as well, and a conflict proves nothing."""
    first, second = await reads.own(merge.parent, merge.merged), await reads.own(merge.commit, merge.merged)
    if second.base != merge.merged or not await reads.one_base(merge.parent, first):
        raise Unproven(UNREADABLE)  # Git merged several merge bases first, a text no answer holds
    before, after = own_change.plain(first.files, second.files), own_change.plain(second.files, first.files)
    places = (first.base, merge.parent, second.base, merge.commit)
    shared = await reads.entries(own_change.common(before, after), places)
    found = await asyncio.to_thread(own_change.difference, before, after, shared)
    if found.changed:
        return None, first.base, second.base
    open_files = list(found.markdown + found.merged)
    if strict:
        open_files += [file for file in after if file.name in found.lists]
        if len(open_files) < len(found.markdown + found.merged + found.lists):  # a list the merge itself lost
            return None, first.base, second.base
    for file in found.moved:
        # both patches have the same lines, so one stands for both
        entries = shared[file.name]
        old_base, new_base = [await reads.text(file.base_name, places[at], entries[at]) or "" for at in (0, 2)]
        # off the loop: a large file takes longer than a request may wait
        if not await asyncio.to_thread(own_change.certain, file, old_base, new_base, entries, work):
            open_files.append(file)
    conflicts: list[own_change.File] = []
    for file in open_files:
        proof = await _resolved(reads, file, places, shared[file.name], work)
        if proof is None:
            return None, first.base, second.base
        if proof == own_change.CONFLICT:
            conflicts.append(file)
    settled = [file for file in conflicts if own_change.both_hold(shared[file.name])]
    if (strict and conflicts) or (settled and not await reads.by_default(settled, places, work)):
        return None, first.base, second.base
    return LISTS if conflicts or (found.lists and not strict) else PATCH, first.base, second.base


async def automatic(app: GitHubApp, item: Due, merge: Merge) -> bool:
    """Whether a merge commit holds nothing but the automatic merge of its two parents (`_merged`, `strict`): every file
    in which it differs from the merged commit is the own change of its first parent, unchanged or merged line by line.
    So the content of a commit somebody else made with the same parents, or of a conflict resolved by hand, is told
    from GitHub's own merge. False where the answers prove nothing (`Unproven`); a failed read is raised."""
    try:
        proof, _old_base, _new_base = await _merged(Reads(app, item), merge, own_change.budget(), strict=True)
    except Unproven:
        return False
    return proof == PATCH


async def judge(app: GitHubApp, item: Due) -> Judged:
    """The comparison of one head (module docstring, "Judged"); a failed read is raised. The merge bases it names are
    the old one of the oldest merge and the new one of the last merge it judged; without a merge both are that of the
    head. A head that adds nothing to the base branch inherits no review, whatever the comparison proved."""
    try:
        if item.outside:
            item = replace(item, base=await Reads(app, item).pull())
        reads = Reads(app, item)
        reason, own, merges = await _walk(reads)
        if reason is not None:
            return Judged(reason=reason)
        bases: list[str] = [] if merges else [await reads.merge_base(item.head)]
        proofs: list[str | None] = [LISTS if own else PATCH]
        work = own_change.budget()
        for merge in merges:
            proof, old_base, new_base = await _merged(reads, merge, work)
            proofs.append(proof)
            bases += [old_base, new_base]
            if proof is None:
                break
        if None not in proofs and await reads.empty(item.head):
            proofs, own = [None], True  # nothing is left to review, so no reduced review either
        if await reads.retargeted():
            return Judged(None, RETARGETED, bases[0], bases[-1])
        if None in proofs:
            return Judged(None, OWN_CHANGE, bases[0], bases[-1], None if own else reads.tip)
        return Judged(LISTS if LISTS in proofs else PATCH, None, bases[0], bases[-1], reads.tip)
    except Unproven as error:
        return Judged(reason=error.reason)


def _due(rows: Sequence[Any]) -> list[Due]:
    return [
        Due(row[0], row[1], str(row[2]), int(row[3]), row[4], row[5], int(row[6]), row[7], row[8], row[9])
        for row in rows
    ]


def due(connection: Any, repos: Collection[UUID]) -> list[Due]:
    """The runs to compare among the core repositories `repos` (`DUE`)."""
    return _due(connection.execute(DUE, {"repos": list(repos)}).fetchall())


def due_outside(connection: Any, org: UUID, now: datetime) -> list[Due]:
    """The runs to compare outside the core repositories of the organization (`DUE_OUTSIDE`)."""
    params = {"org": org, "since": now - OUTSIDE_WINDOW, "limit": OUTSIDE_MAX}
    return _due(connection.execute(DUE_OUTSIDE, params).fetchall())


def pending(connection: Any, repo: UUID, number: int, head: str) -> frozenset[int]:
    """The runs whose comparison at `head` is still to come (`PENDING`)."""
    rows = connection.execute(PENDING, {"repo": repo, "number": number, "head": head}).fetchall()
    return frozenset(int(row[0]) for row in rows)


def keep(connection: Any, item: Due, judged: Judged, *, switches: Any, now: datetime) -> bool:
    """Store the comparison and carry the record over when it proved the review (module docstring, "Kept"); whether a
    record was carried. Nothing is stored for a head that moved, a pull request that is no longer open or no longer goes
    into the compared base branch, a run the head has a review of its own for and while the newest record of either run
    names a merge blocker. A head that adds nothing to its base inherits no review: its comparison is stored as
    `OWN_CHANGE`, whatever it proved, because the change that was reviewed is gone."""
    from agent_hub.records import store as records  # noqa: PLC0415 - the records import the pulls area

    if item.outside:
        row = connection.execute(LOCK_OUTSIDE, (item.repo_id,)).fetchone()
        own = records.review_recorded_outside(connection, item.repo_id, item.head, item.run)
    else:
        row = connection.execute(LOCK, (item.repo_id, item.number)).fetchone()
        own = records.review_recorded(connection, item.repo_id, item.number, item.head, item.run)
    if row is None or tuple(row[:3]) != (item.head, item.base, True) or own is not None:
        return False
    if row[3]:
        judged = Judged(reason=OWN_CHANGE, old_base=judged.old_base, new_base=judged.new_base)
    if item.outside:
        blocked = connection.execute(BLOCKED_OUTSIDE, (item.repo_id,)).fetchone()
    else:
        blocked = connection.execute(BLOCKED, (item.repo_id, item.number)).fetchone()
    if blocked != (0,):
        return False
    values = {
        "org": item.org,
        "repo": None if item.outside else item.repo_id,
        "pull": item.repo_id if item.outside else None,
        "number": item.number,
        "head": item.head,
        "run": item.run,
        "reviewed": item.reviewed,
        "record": item.record,
        "proof": judged.proof,
        "reason": judged.reason,
        "old_base": judged.old_base,
        "new_base": judged.new_base,
        "kept_base": judged.kept_base,
        "at": now,
    }
    if connection.execute(INSERT, values).fetchone() is None or judged.proof is None:
        return False
    stored = records.carry_record(connection, item.org, item.record, head=item.head, proof=judged.proof, now=now)
    if item.outside:
        from agent_hub.records import outside_light  # noqa: PLC0415 - it imports the pull-request flow

        outside_light.mark(connection, stored.record, switches=switches, now=now)
    else:
        records.decide_review(connection, stored, switches=switches, now=now)
    return True


@dataclass
class Pace:
    """What a process keeps between two passes: the time of the last one, the refusals counted and the time before
    which a comparison is not read again, each by comparison."""

    last: float | None = None
    failed: dict[tuple[UUID, int, str, str], tuple[int, float]] = field(default_factory=dict)

    def waits(self, item: Due, at: float) -> bool:
        """A failed read of the comparison is not tried again yet."""
        return item.key in self.failed and at < self.failed[item.key][1]

    def fail(self, item: Due, code: str, at: float) -> bool:
        """Count a failed read; whether it is final (module docstring, "Failed reads")."""
        tries = self.failed.get(item.key, (0, 0.0))[0] + (code not in TRANSIENT)
        self.failed[item.key] = (tries, at + RETRY_SECONDS)
        return tries >= TRIES

    def later(self, item: Due, at: float) -> None:
        """Ask for the pull request again after `LATER_SECONDS`."""
        self.failed[item.key] = (0, at + LATER_SECONDS)


PACE = Pace()
OUTSIDE = Pace()


async def _judged(app: GitHubApp, item: Due, pace: Pace, at: float) -> Judged | None:
    """`judge`, None while a failed read is to be tried again; a read the budget holds is raised."""
    try:
        return await judge(app, item)
    except Later:
        pace.later(item, at)
        return None
    except GitHubAppError as error:
        if error.code in HOLDING:
            raise
        return Judged(reason=UNREADABLE) if pace.fail(item, error.code, at) else None


async def _run(context: Any, app: GitHubApp, pace: Pace, find: Callable[[Any, datetime], list[Due]]) -> list[Due]:
    """One pass over the runs `find` names (module docstring); those whose review was carried over."""
    switches = context.config.features
    now = context.clock()
    at = now.timestamp()
    if not switches.enabled(RECORDS_DECIDE) or (pace.last is not None and at - pace.last < PASS_SECONDS):
        return []
    pace.last = at
    with transaction(context.pool) as connection:
        found = find(connection, now)
    keys = {item.key for item in found}
    pace.failed = {key: value for key, value in pace.failed.items() if key in keys}
    answers: dict[tuple[UUID, int, str, str], Judged | None] = {}
    carried: list[Due] = []
    for item in [item for item in found if not pace.waits(item, at)][:PER_PASS]:
        if item.key not in answers:  # Review 1 and Review 2 of one head share the comparison
            answers[item.key] = await _judged(app, item, pace, at)
        judged = answers[item.key]
        if judged is None:
            continue
        with transaction(context.pool) as connection:
            if keep(connection, item, judged, switches=switches, now=now):
                carried.append(item)
    return carried


async def judge_due(context: Any, app: GitHubApp, repos: Collection[UUID], pace: Pace = PACE) -> set[UUID]:
    """One pass of comparisons of the core repositories `repos` in the reader's pass (module docstring); the
    organizations of which a review was carried over."""
    from agent_hub.pulls import signals  # noqa: PLC0415 - the hand-off imports the pulls area

    carried = await _run(context, app, pace, lambda connection, _now: due(connection, repos))
    for item in carried:
        # the record moved the pull request's `changed_at`: the reader builds the facts of its head again
        signals.on_recorded(signals.RECORDED, {"repo_id": item.repo_id, "number": item.number})
    return {item.org for item in carried}


def outside_on(context: Any) -> bool:
    """Whether the hub carries reviews over outside the core repositories: it keeps their pull requests
    (`records.outside.on`) and the records decide. The switch of the hub's own Ready and merge there
    (`pull_records_outside_hub`) is no condition: the carried record also answers a device and the page."""
    from agent_hub.records import outside  # noqa: PLC0415 - the records import the pulls area

    switches = getattr(getattr(context, "config", None), "features", None)
    return switches is not None and outside.on(switches) and bool(switches.enabled(RECORDS_DECIDE))


async def judge_outside(context: Any, app: GitHubApp | None, scope: Any, pace: Pace = OUTSIDE) -> int:
    """One pass of comparisons outside the core repositories with the client bound to what the installation reaches and
    the installation's `scope` (`github_access.Scope`); how many reviews were carried over. A carried review may finish
    a head without any check, so it wakes the job that holds such a head, as a recorded one does
    (`records.outside_merge.finished_later`)."""
    from agent_hub.records import outside, outside_hold  # noqa: PLC0415 - the records import the pulls area

    if app is None or scope is None or not scope.known or not outside_on(context):
        return 0
    org = UUID(str(scope.org_id))

    def find(connection: Any, now: datetime) -> list[Due]:
        return [item for item in due_outside(connection, org, now) if scope.reaches(item.repo)]

    carried = await _run(context, app, pace, find)
    if carried:
        outside_hold.wake()
        outside.wake_read()
    return len(carried)
