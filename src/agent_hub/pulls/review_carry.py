"""A review stays valid at a head that only takes the base branch in (ADR-2930): the hub proves it and carries the
review record over.

A review record counts for the head it names. A merge into `develop` makes other open pull requests take `develop` in;
their new head changes nothing of their own change, and this module carries Review 1 and Review 2 over to it.

- **Due** (`DUE`): an open pull request into `develop` of a listed coordinated repository whose newest review record of
  a run - the record of a review, never a carried one - has no merge blocker and names another head, while the head has
  no comparison of that run yet. So each head is compared once per run, always with the head that was reviewed.
- **Judged** (`judge`), with the reader's read-only App, never in a request:
  1. from the new head back along the first parent to the reviewed head every commit is a merge of two parents whose
     second one is on the base branch (`own_commit`, `other_branch`; at most `MAX_STEPS`, `too_many`). A merge of the
     platform's conflict operation is such a commit, a rebase or a forced push is not;
  2. the own change of both heads - GitHub's comparison with the base branch, the diff against the merge base - is the
     same (`agent_hub.pulls.own_change`): by its patches (`patch`), or with a list or Markdown file that holds both
     sides (`lists`). Another difference, a conflict resolved in a code file included, is `own_change`; a comparison
     GitHub may have cut (`MAX_FILES` files, a next page) proves nothing (`too_large`).
- **Failed reads**: one the budget holds ends the pass (raised); any other one is tried again after `RETRY_SECONDS`, and
  a refusal GitHub repeats `TRIES` times is `unreadable`. A failure that may pass (`TRANSIENT`) is never recorded.
- **Kept** (`keep`), in one transaction that holds the pull request's row and only while the head is still the compared
  one and has no review record of the run itself: the comparison (`hub.pull_record_comparison`, SHAs and codes only,
  E-67) and, when it proved the review, the carried record (`records.store.carry_record`), which then decides as a
  review record does (`records.store.decide_review`): the review columns, the merge decision, the page and the start of
  the light checks read it. A review of the head itself counts instead of it (`records.lists.DECIDING`).
- **Pending** (`pending`): the runs of a head whose comparison is still to come; the coordinator gives no review job for
  them meanwhile (`coordinator.machine.Facts.comparing`).

`judge_due` runs in the reader's pass on its loop and budget, at most every `PASS_SECONDS` and `PER_PASS` heads at a
time, while the review records decide (switch `records_decide`): without them a comment decides, and nothing is carried.
"""

from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, LiteralString
from urllib.parse import quote
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.features import RECORDS_DECIDE
from agent_hub.pulls import lists, own_change
from agent_hub.pulls.github_app import GitHubApp, GitHubAppError

BASE = "develop"
"""The one base branch a review stays valid for (`DUE`): a pull request into another one is reviewed again."""
PASS_SECONDS = 2.0
PER_PASS = 5
MAX_STEPS = 20
"""The merges between the reviewed head and the new one that are followed at most."""
MAX_FILES = 300
"""GitHub's comparison lists at most this many files: a list that long may be cut."""
RETRY_SECONDS = 30.0
TRIES = 3
TRANSIENT = frozenset({"unavailable", "timeout", "unreachable"})
HOLDING = frozenset({"throttled", "rate_limited"})
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
ON_BASE = frozenset({"behind", "identical"})
"""GitHub's `status` of the comparison of the base branch with a commit that is on it."""

PATCH, LISTS = "patch", "lists"
OWN_COMMIT, OTHER_BRANCH, TOO_MANY = "own_commit", "other_branch", "too_many"
OWN_CHANGE, TOO_LARGE, UNREADABLE = "own_change", "too_large", "unreadable"

_NEWEST: LiteralString = (
    "SELECT DISTINCT ON (y.run) y.run, y.id, y.head_sha, y.blockers, y.at FROM hub.pull_record y WHERE {pull}"
    " AND y.kind = 'review' ORDER BY y.run, y.at DESC, y.id DESC"
)
_UNCOMPARED: LiteralString = (
    " NOT EXISTS (SELECT 1 FROM hub.pull_record_comparison c WHERE c.repo_id = {repo} AND c.number = {number}"
    " AND c.head_sha = {head} AND c.run = x.run)"
)
DUE: LiteralString = (
    "SELECT p.org_id, p.repo_id, r.full_name, p.number, p.base, p.head_sha, x.run, x.id, x.head_sha"
    " FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id CROSS JOIN LATERAL ("
    + _NEWEST.replace("{pull}", "y.repo_id = p.repo_id AND y.number = p.number")
    + ") x WHERE p.repo_id = ANY(%(repos)s) AND p.state = 'open' AND p.base = %(base)s AND NOT p.release"
    " AND r.unlisted_at IS NULL AND r.coordinated AND x.blockers = 0 AND x.head_sha <> p.head_sha AND"
    + _UNCOMPARED.replace("{repo}", "p.repo_id").replace("{number}", "p.number").replace("{head}", "p.head_sha")
    + " ORDER BY x.at DESC, p.number DESC, x.run"
)
"""The runs to compare (module docstring, "Due"), the newest review first: the records of each open pull request by
`pull_record_by_pull`, the comparison by its key."""
PENDING: LiteralString = (
    "SELECT x.run FROM ("
    + _NEWEST.replace("{pull}", "y.repo_id = %(repo)s AND y.number = %(number)s")
    + ") x WHERE x.blockers = 0 AND x.head_sha <> %(head)s AND"
    + _UNCOMPARED.replace("{repo}", "%(repo)s").replace("{number}", "%(number)s").replace("{head}", "%(head)s")
)
LOCK: LiteralString = "SELECT head_sha, state FROM hub.core_pull WHERE repo_id = %s AND number = %s FOR NO KEY UPDATE"
"""The pull request's row, held to the end as `records.store.LOCK_PULL` (key `core_pull_repo_id_number_key`)."""
INSERT: LiteralString = (
    "INSERT INTO hub.pull_record_comparison (org_id, repo_id, number, head_sha, run, reviewed_head, record_id,"
    " proof, reason, old_base, new_base, at) VALUES (%(org)s, %(repo)s, %(number)s, %(head)s, %(run)s,"
    " %(reviewed)s,"
    " %(record)s, %(proof)s, %(reason)s, %(old_base)s, %(new_base)s, %(at)s) ON CONFLICT DO NOTHING RETURNING run"
)


@dataclass(frozen=True)
class Due:
    """One run of one head to compare (a row of `DUE`)."""

    org: UUID
    repo_id: UUID
    repo: str
    number: int
    base: str
    head: str
    run: int
    record: UUID
    reviewed: str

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


@dataclass(frozen=True)
class OwnChange:
    """The own change of a head: its merge base with the base branch and its files."""

    base: str
    files: tuple[own_change.File, ...]


class Unproven(Exception):
    """A read that proves nothing; `reason` is `TOO_LARGE` or `UNREADABLE`."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _file(item: object) -> own_change.File:
    """A file of GitHub's comparison; a rename without a change has an empty patch, not none."""
    found = item if isinstance(item, dict) else {}
    name, status, previous, patch = (found.get(key) for key in ("filename", "status", "previous_filename", "patch"))
    if not isinstance(name, str) or not isinstance(status, str) or not isinstance(previous, str | None):
        raise Unproven(UNREADABLE)
    if patch is None and status == "renamed" and found.get("changes") == 0:
        patch = ""
    return own_change.File(name, status, previous, patch if isinstance(patch, str) else None)


class Reads:
    """The reads of one comparison over the reader's App client."""

    def __init__(self, app: GitHubApp, item: Due) -> None:
        self.app = app
        self.item = item

    async def parents(self, sha: str) -> list[str]:
        """The parents of a commit, in their order."""
        data = (await self.app.rest(f"/repos/{self.item.repo}/git/commits/{sha}")).data
        found = data.get("parents") if isinstance(data, dict) else None
        shas = [item.get("sha") if isinstance(item, dict) else None for item in found or ()]
        if not isinstance(found, list) or not all(isinstance(value, str) and SHA.fullmatch(value) for value in shas):
            raise Unproven(UNREADABLE)
        return [str(value) for value in shas]

    async def compare(self, sha: str) -> tuple[dict[str, Any], bool]:
        """GitHub's comparison of the base branch with a commit and whether a next page follows; it carries patches, so
        nothing of it is kept (E-67)."""
        base = quote(self.item.base, safe="")
        answer = await self.app.rest(f"/repos/{self.item.repo}/compare/{base}...{sha}", keep=False)
        if not isinstance(answer.data, dict):
            raise Unproven(UNREADABLE)
        return answer.data, answer.has_next

    async def on_base(self, sha: str) -> bool:
        """Whether a commit is on the base branch."""
        return (await self.compare(sha))[0].get("status") in ON_BASE

    async def own(self, sha: str) -> OwnChange:
        """The own change of a head."""
        data, more = await self.compare(sha)
        found, files = data.get("merge_base_commit"), data.get("files")
        base = found.get("sha") if isinstance(found, dict) else None
        if not isinstance(base, str) or SHA.fullmatch(base) is None or not isinstance(files, list):
            raise Unproven(UNREADABLE)
        if more or len(files) >= MAX_FILES:
            raise Unproven(TOO_LARGE)
        return OwnChange(base, tuple(_file(item) for item in files))

    async def _content(self, path: str, ref: str) -> dict[str, Any] | None:
        """GitHub's answer for a file at a commit, None where it is absent."""
        try:
            address = f"/repos/{self.item.repo}/contents/{quote(path, safe='/')}"
            data = (await self.app.rest(address, {"ref": ref}, keep=False)).data
        except GitHubAppError as error:
            if error.code == "not_found":
                return None
            raise
        if not isinstance(data, dict):  # a directory
            raise Unproven(UNREADABLE)
        return data

    async def blob(self, path: str, ref: str) -> str | None:
        """The blob ID of a file at a commit, None where it is absent."""
        found = await self._content(path, ref)
        if found is None:
            return None
        sha = found.get("sha")
        if not isinstance(sha, str) or SHA.fullmatch(sha) is None:
            raise Unproven(UNREADABLE)
        return sha

    async def text(self, path: str, ref: str) -> str:
        """The text of a list at a commit, empty where it is absent."""
        found = await self._content(path, ref)
        if found is None:
            return ""
        content = found.get("content")
        if found.get("encoding") != "base64" or not isinstance(content, str):  # larger than GitHub answers
            raise Unproven(TOO_LARGE)
        try:
            return base64.b64decode(content).decode()
        except (binascii.Error, UnicodeDecodeError):
            raise Unproven(UNREADABLE) from None


async def _walk(reads: Reads) -> str | None:
    """Why the commits from the new head back to the reviewed one are more than merges of the base branch; None when
    they are not (module docstring, "Judged", 1)."""
    commit = reads.item.head
    for _ in range(MAX_STEPS):
        if commit == reads.item.reviewed:
            return None
        parents = await reads.parents(commit)
        if len(parents) != 2:
            return OWN_COMMIT
        if not await reads.on_base(parents[1]):
            return OTHER_BRANCH
        commit = parents[0]
    return None if commit == reads.item.reviewed else TOO_MANY


async def _same(reads: Reads, name: str, places: tuple[str, str, str, str], *, unpatched: bool) -> str | None:
    """Whether a file whose patches differ is the same own change by its contents at the old merge base, the reviewed
    head, the new merge base and the new head: `LISTS`, `PATCH` or None."""
    if name in own_change.lists_of(reads.item.repo, lists.PATHS, lists.DEFAULT):
        old_base, reviewed, new_base, head = [await reads.text(name, place) for place in places]
        return LISTS if own_change.rows_kept(old_base, reviewed, new_base, head) else None
    if not unpatched:
        return None
    old, own, new, now = [await reads.blob(name, place) for place in places]
    return PATCH if own_change.same_contents(old, own, new, now) else None


async def judge(app: GitHubApp, item: Due) -> Judged:
    """The comparison of one head (module docstring, "Judged"); a failed read is raised."""
    reads = Reads(app, item)
    try:
        reason = await _walk(reads)
        if reason is not None:
            return Judged(reason=reason)
        before, after = await reads.own(item.reviewed), await reads.own(item.head)
        found = own_change.difference(before.files, after.files)
        places = (before.base, item.reviewed, after.base, item.head)
        proof = LISTS if found.kept else PATCH
        for name in found.changed:
            same = await _same(reads, name, places, unpatched=name in found.unpatched)
            if same is None:
                return Judged(None, OWN_CHANGE, before.base, after.base)
            proof = LISTS if LISTS in (same, proof) else PATCH
        return Judged(proof, None, before.base, after.base)
    except Unproven as error:
        return Judged(reason=error.reason)


def due(connection: Any, repos: Collection[UUID]) -> list[Due]:
    """The runs to compare among the repositories `repos` (`DUE`)."""
    rows = connection.execute(DUE, {"repos": list(repos), "base": BASE}).fetchall()
    return [Due(row[0], row[1], str(row[2]), int(row[3]), row[4], row[5], int(row[6]), row[7], row[8]) for row in rows]


def pending(connection: Any, repo: UUID, number: int, head: str) -> frozenset[int]:
    """The runs whose comparison at `head` is still to come (`PENDING`)."""
    rows = connection.execute(PENDING, {"repo": repo, "number": number, "head": head}).fetchall()
    return frozenset(int(row[0]) for row in rows)


def keep(connection: Any, item: Due, judged: Judged, *, switches: Any, now: datetime) -> bool:
    """Store the comparison and carry the record over when it proved the review (module docstring, "Kept"); whether a
    record was carried. Nothing is stored for a head that moved, a pull request that is no longer open and a run the
    head has a review of its own for."""
    from agent_hub.records import store as records  # noqa: PLC0415 - the records import the pulls area

    row = connection.execute(LOCK, (item.repo_id, item.number)).fetchone()
    if row is None or tuple(row) != (item.head, "open"):
        return False
    if records.review_recorded(connection, item.repo_id, item.number, item.head, item.run) is not None:
        return False
    values = {
        "org": item.org,
        "repo": item.repo_id,
        "number": item.number,
        "head": item.head,
        "run": item.run,
        "reviewed": item.reviewed,
        "record": item.record,
        "proof": judged.proof,
        "reason": judged.reason,
        "old_base": judged.old_base,
        "new_base": judged.new_base,
        "at": now,
    }
    if connection.execute(INSERT, values).fetchone() is None or judged.proof is None:
        return False
    stored = records.carry_record(connection, item.org, item.record, head=item.head, proof=judged.proof, now=now)
    records.decide_review(connection, stored, switches=switches, now=now)
    return True


@dataclass
class Pace:
    """What a process keeps between two passes: the time of the last one and the failed reads, by comparison."""

    last: float | None = None
    failed: dict[tuple[UUID, int, str, str], tuple[int, float]] = field(default_factory=dict)

    def waits(self, item: Due, at: float) -> bool:
        """A failed read of the comparison is not tried again yet."""
        return item.key in self.failed and at - self.failed[item.key][1] < RETRY_SECONDS

    def fail(self, item: Due, code: str, at: float) -> bool:
        """Count a failed read; whether it is final (module docstring, "Failed reads")."""
        tries = self.failed.get(item.key, (0, 0.0))[0] + (code not in TRANSIENT)
        self.failed[item.key] = (tries, at)
        return tries >= TRIES


PACE = Pace()


async def _judged(app: GitHubApp, item: Due, pace: Pace, at: float) -> Judged | None:
    """`judge`, None while a failed read is to be tried again; a read the budget holds is raised."""
    try:
        return await judge(app, item)
    except GitHubAppError as error:
        if error.code in HOLDING:
            raise
        return Judged(reason=UNREADABLE) if pace.fail(item, error.code, at) else None


async def judge_due(context: Any, app: GitHubApp, repos: Collection[UUID], pace: Pace = PACE) -> set[UUID]:
    """One pass of comparisons in the reader's pass (module docstring); the organizations of which a review was carried
    over."""
    from agent_hub.pulls import signals  # noqa: PLC0415 - the hand-off imports the pulls area

    switches = context.config.features
    now = context.clock()
    at = now.timestamp()
    if not switches.enabled(RECORDS_DECIDE) or (pace.last is not None and at - pace.last < PASS_SECONDS):
        return set()
    pace.last = at
    with transaction(context.pool) as connection:
        found = due(connection, repos)
    keys = {item.key for item in found}
    pace.failed = {key: value for key, value in pace.failed.items() if key in keys}
    answers: dict[tuple[UUID, int, str, str], Judged | None] = {}
    changed: set[UUID] = set()
    for item in [item for item in found if not pace.waits(item, at)][:PER_PASS]:
        if item.key not in answers:  # Review 1 and Review 2 of one head share the comparison
            answers[item.key] = await _judged(app, item, pace, at)
        judged = answers[item.key]
        if judged is None:
            continue
        with transaction(context.pool) as connection:
            carried = keep(connection, item, judged, switches=switches, now=now)
        if carried:
            changed.add(item.org)
            # the record moved the pull request's `changed_at`: the reader builds the facts of its head again
            signals.on_recorded(signals.RECORDED, {"repo_id": item.repo_id, "number": item.number})
    return changed
