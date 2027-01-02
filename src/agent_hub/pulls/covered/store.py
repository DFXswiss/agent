"""The state of the pull requests of the covered repositories (`hub.covered_pull`, ADR-4518).

Two writers bring values here: a stored webhook delivery (`agent_hub.pulls.covered.delivery`) and a read of GitHub
(`agent_hub.pulls.covered.reader`). Both write through `put`, which works out what follows from the values
(`agent_hub.pulls.derive`, as for the core repositories) and moves `changed_at` only when a value a list shows changed.

**The next read** (`due_at`): a delivery makes a pull request due at once, or `READ_SECONDS` after GitHub was last asked
for it (`mark`), so GitHub is asked at most once a minute for one pull request. A read claims it (`claim`) for
`CLAIM_SECONDS`, and what comes meanwhile makes it due again.

**Reviews** (`reviews`): per run the record of the platform that decides for the head
(`agent_hub.records.outside.REVIEWS`, only read), else the newest review comment of the pull request. The records are
read only while the hub keeps them for pull requests outside the core repositories (`outside.kept`), as every reader of
them does; without them the comments decide.

**The responsible task** (`TASKS`), for display only: the task that registered the pull request
(`hub.pull_record_pull`), else the one of its newest open link (`hub.pr_link_pull`), else the one its title names. No
row of `hub.core_pull_task` is written.

**The order of the rows.** A transaction that writes the row of a repository and rows of its pull requests takes the
repository's row first, everywhere: the reader holds it before it looks at a pull request (`hold`, in `write_read`,
`write_gone` and `write_unread`), as `write_listed` and the job `pulls.covered_repos` do (`repos.settle`). So two of
them never wait for each other's rows. A delivery writes pull requests alone.

**A name is not the repository** (`Repo.github_id`, `covered_repo.name_taken_at`). GitHub gives the name of a renamed
or deleted repository to another one. A read is bound to the repository it was asked for: its claim keeps GitHub's ID
the row had (`Claim.github_id`), and under the row's lock an answer whose row keeps another ID by then writes nothing
(`same`). What other tables say of a pull request by the repository's name - a registration, a link, a review record -
counts only from the time the present repository took the name (`SINCE`): the pull request of the same number there
inherits no attribution and no result of the one before.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import IntEnum
from typing import Any, LiteralString, NamedTuple, cast
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.pulls import a38_reviews, derive, shown
from agent_hub.pulls import store as core
from agent_hub.pulls.graphql import Comment, Pull
from agent_hub.pulls.rules import ReviewComment
from agent_hub.pulls.sync import new_id

READ_SECONDS = 60
"""GitHub is asked at most once in this time for one pull request."""
CLAIM_SECONDS = 300
"""When a claimed read that wrote nothing is tried again."""
PAGE = 200
"""The open pull requests one statement of `refresh` looks at."""


@dataclass(frozen=True)
class Repo:
    """A covered repository as the reader and the delivery need it."""

    id: UUID
    org_id: UUID
    full_name: str
    default_branch: str | None
    state: str = "covered"
    interval_seconds: int = 1800
    due_at: datetime | None = None
    only_created: bool = False
    """No webhook covers it: only the pull requests the platform created are kept (`created`, ADR-4675)."""
    github_id: int | None = None
    """GitHub's ID of the repository as the row kept it when it was read; None before GitHub said one."""


_REPO: LiteralString = (
    "c.id, c.org_id, c.full_name, c.default_branch, c.state, c.interval_seconds, c.due_at, c.only_created, c.github_id"
)
REPO_COLUMNS: LiteralString = _REPO
"""The columns of `hub.covered_repo c` in the order of `Repo`."""
READ_STATES: LiteralString = "c.state IN ('covered', 'forbidden')"
"""The states the reader reads: a refused repository is asked again, so a lifted refusal shows."""
READABLE: LiteralString = (
    "SELECT " + _REPO + " FROM hub.covered_repo c WHERE c.org_id = %s AND " + READ_STATES + " ORDER BY c.due_at, c.id"
)
NAMED: LiteralString = (
    "SELECT " + _REPO + " FROM hub.covered_repo c WHERE c.full_name = %(name)s"
    " AND (%(github_id)s::bigint IS NULL OR c.github_id IS NULL OR c.github_id = %(github_id)s::bigint)"
    " AND " + READ_STATES
)
"""The read rows of a name. With GitHub's ID of the repository a delivery names, a row that keeps another ID is left
out: GitHub gives the name of a renamed or deleted repository to another one, and a delivery can arrive late."""


HOLD: LiteralString = "SELECT c.github_id FROM hub.covered_repo c WHERE c.id = %s FOR NO KEY UPDATE"
"""The repository's row, held until the transaction ends, with GitHub's ID it keeps now. The lock is the one an update
of the row takes: it waits for every other writer of the row and for no insert of a pull request, which only needs the
row to stay (the foreign key)."""
SINCE: LiteralString = "coalesce(c.name_taken_at, '-infinity')"
"""From when on a word other tables keep by the name of the covered repository `c` is one of the repository that has
the name now (module docstring): from the time another repository took the name, by GitHub's ID, and always for a
name no other repository took."""


def hold(connection: Any, repo: Repo) -> int | None:
    """Hold the repository's row to the end of the transaction, before any row of its pull requests (module docstring,
    "The order of the rows"); GitHub's ID the row keeps now, None while it has none."""
    row = connection.execute(HOLD, (repo.id,)).fetchone()
    return None if row is None or row[0] is None else int(row[0])


def same(kept: int | None, asked: int | None) -> bool:
    """Whether the row that keeps GitHub's ID `kept` is of the repository with the ID `asked`. An unknown ID on either
    side says nothing against it, as for a delivery (`NAMED`)."""
    return kept is None or asked is None or kept == asked


def readable(connection: Any, org_id: UUID | str) -> list[Repo]:
    """The repositories of the organization the reader reads, the one due first in front."""
    return [Repo(*row) for row in connection.execute(READABLE, (org_id,)).fetchall()]


def named(connection: Any, full_name: str, github_id: int | None = None) -> list[Repo]:
    """The rows of a repository, one per organization that covers it; with `github_id`, GitHub's ID of the repository
    a delivery is of, without the rows that keep another one (`NAMED`)."""
    asked = {"name": full_name, "github_id": github_id}
    return [Repo(*row) for row in connection.execute(NAMED, asked).fetchall()]


# --------------------------------------------------------------------------------------------------------- the facts

FACTS: LiteralString = (
    "SELECT p.id, p.org_id, p.repo_id, p.number, p.created_at, coalesce(p.changed_at, p.read_at), p.release, tt.id,"
    " tt.wg_id, "
    + shown.PERSON
    + ", jsonb_build_object('draft', p.draft, 'mergeable', p.mergeable, 'mergeable_current', p.mergeable_current,"
    " 'ci', p.ci, 'release', p.release, 'title', p.title, 'labels', p.labels, 'merge_ready', p.merge_ready,"
    " 'merge_hold', NULL::jsonb, 'review1_result', p.review1_result, 'review1_on_head', p.review1_on_head,"
    " 'review2_result', p.review2_result, 'review2_on_head', p.review2_on_head)"
    " FROM hub.covered_pull p LEFT JOIN hub.task tt ON tt.id = p.responsible_task"
    " WHERE p.id = ANY(%(ids)s) AND p.state = 'open'"
)
"""The open ones among the pull requests, in the column order of `agent_hub.pulls.shown.FACTS`. The hub merges none of
them and stores no merge decision, so nothing of the hub holds one (`merge_hold`)."""


def facts(connection: Any, ids: Collection[UUID]) -> list[tuple[Any, ...]]:
    """The rows of `FACTS`, each one that `agent_hub.pulls.shown.facts_of` takes."""
    return cast(list[tuple[Any, ...]], connection.execute(FACTS, {"ids": list(ids)}).fetchall())


# --------------------------------------------------------------------------------------------------------- the writes

_VALUES = (
    "title",
    "author",
    "draft",
    "labels",
    "state",
    "base",
    "head",
    "head_sha",
    "created_at",
    "updated_at",
    "merged_at",
    "closed_at",
    "mergeable",
    "mergeable_current",
    "ci",
    "rollup",
    "comments",
    "review1_result",
    "review1_head_sha",
    "review1_on_head",
    "review2_result",
    "review2_head_sha",
    "review2_on_head",
    "merge_ready",
    "release",
    "changed_at",
    "read_at",
    "asked_at",
    "due_at",
    "generation",
)
_SILENT = frozenset({"created_at", "updated_at", "rollup", "changed_at", "read_at", "asked_at", "due_at", "generation"})
"""What moves without a change a list shows."""
_NEW: Mapping[str, Any] = {
    "mergeable": None,
    "mergeable_current": False,
    "ci": "none",
    "rollup": None,
    "comments": 0,
    "review1_result": None,
    "review1_head_sha": None,
    "review2_result": None,
    "review2_head_sha": None,
    "read_at": None,
    "asked_at": None,
    "due_at": None,
    "generation": 0,
}
_NAMES: LiteralString = (
    "title, author, draft, labels, state, base, head, head_sha, created_at, updated_at, merged_at, closed_at,"
    " mergeable, mergeable_current, ci, rollup, comments, review1_result, review1_head_sha, review1_on_head,"
    " review2_result, review2_head_sha, review2_on_head, merge_ready, release, changed_at, read_at, asked_at, due_at,"
    " generation"
)
_FOUND: LiteralString = "SELECT " + _NAMES + " FROM hub.covered_pull WHERE repo_id = %s AND number = %s FOR UPDATE"
_PUT: LiteralString = (
    "INSERT INTO hub.covered_pull (id, org_id, repo_id, number, "
    + _NAMES
    + ") VALUES (%(id)s, %(org)s, %(repo)s, %(number)s, %(title)s, %(author)s, %(draft)s, %(labels)s, %(state)s,"
    " %(base)s, %(head)s, %(head_sha)s, %(created_at)s, %(updated_at)s, %(merged_at)s, %(closed_at)s, %(mergeable)s,"
    " %(mergeable_current)s, %(ci)s, %(rollup)s, %(comments)s, %(review1_result)s, %(review1_head_sha)s,"
    " %(review1_on_head)s, %(review2_result)s, %(review2_head_sha)s, %(review2_on_head)s, %(merge_ready)s, %(release)s,"
    " %(changed_at)s, %(read_at)s, %(asked_at)s, %(due_at)s, %(generation)s)"
    " ON CONFLICT ON CONSTRAINT covered_pull_number"
    " DO UPDATE SET ("
    + _NAMES
    + ") = (EXCLUDED.title, EXCLUDED.author, EXCLUDED.draft, EXCLUDED.labels, EXCLUDED.state, EXCLUDED.base,"
    " EXCLUDED.head, EXCLUDED.head_sha, EXCLUDED.created_at, EXCLUDED.updated_at, EXCLUDED.merged_at,"
    " EXCLUDED.closed_at, EXCLUDED.mergeable, EXCLUDED.mergeable_current, EXCLUDED.ci, EXCLUDED.rollup,"
    " EXCLUDED.comments, EXCLUDED.review1_result, EXCLUDED.review1_head_sha, EXCLUDED.review1_on_head,"
    " EXCLUDED.review2_result, EXCLUDED.review2_head_sha, EXCLUDED.review2_on_head, EXCLUDED.merge_ready,"
    " EXCLUDED.release, EXCLUDED.changed_at, EXCLUDED.read_at, EXCLUDED.asked_at, EXCLUDED.due_at,"
    " EXCLUDED.generation) RETURNING id"
)


TURN: LiteralString = "SELECT nextval('hub.covered_turn')"
"""The next value of the counter of this area (migration `20261231160000_covered_told`): it only grows, across every
repository, and a value drawn later is the greater one also when the transaction that drew the earlier one ends
later."""


def turn(connection: Any) -> int:
    """The next turn (`TURN`): the `generation` of a row a `pull_request` delivery writes (`delivery`), and the mark a
    reconciliation draws before it asks GitHub for its list (`reader.Waiting.mark`). So a row with a `generation` above
    a mark was written by a delivery after that mark was drawn."""
    return int(connection.execute(TURN).fetchone()[0])


_FIRST: LiteralString = (
    "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('covered_pull:' || %s::uuid || ':' || %s, 0))"
)
"""The place of a pull request the hub does not hold yet, held to the end of the transaction (`found`)."""


def found(connection: Any, repo: Repo, number: int) -> dict[str, Any] | None:
    """The stored values of a pull request, its row held to the end of the transaction; None for one the hub does not
    hold. There is no row to hold then, so the caller holds the pull request's place instead (`_FIRST`) and looks
    again: of two writers that both found nothing, a delivery and a read of GitHub, the second waits here for the
    first, then finds its row with its `generation` and decides with it, instead of writing its own older answer over
    it at the unique key of `_PUT`. Two statements more, only for a pull request the hub does not hold."""
    row = connection.execute(_FOUND, (repo.id, number)).fetchone()
    if row is None:
        connection.execute(_FIRST, (repo.id, number))
        row = connection.execute(_FOUND, (repo.id, number)).fetchone()
    return None if row is None else dict(zip(_VALUES, row, strict=True))


def put(
    connection: Any, repo: Repo, number: int, values: Mapping[str, Any], *, before: dict[str, Any] | None, now: datetime
) -> None:
    """Write `values` over the stored ones (`before`, of `found`) with what follows from them."""
    after = {**(before or _NEW), **values}
    told = derive.derive(
        derive.Facts(
            state=after["state"],
            draft=after["draft"],
            title=after["title"],
            labels=after["labels"],
            base=after["base"],
            head=after["head"],
            head_sha=after["head_sha"],
            mergeable=after["mergeable"],
            mergeable_current=after["mergeable_current"],
            ci=after["ci"],
            review1_result=after["review1_result"],
            review1_head_sha=after["review1_head_sha"],
            review2_result=after["review2_result"],
            review2_head_sha=after["review2_head_sha"],
        ),
        repo.default_branch,
    )
    after |= {
        "merge_ready": told.merge_ready,
        "release": told.release,
        "review1_on_head": told.review1_on_head,
        "review2_on_head": told.review2_on_head,
    }
    if before is None:
        after["changed_at"] = min(now, after["updated_at"])
    elif any(before[name] != after[name] for name in _VALUES if name not in _SILENT):
        after["changed_at"] = now
    if after["state"] != "open":
        after["due_at"] = None
    keys = {"id": new_id(now), "org": repo.org_id, "repo": repo.id, "number": number}
    row = connection.execute(_PUT, {**keys, **after}).fetchone()
    if before is None or before["title"] != after["title"]:
        connection.execute(TASKS, {"ids": [row[0]]})


# ------------------------------------------------------------------------------------------------- what is read next

_SOON: LiteralString = (
    "LEAST(coalesce(p.due_at, 'infinity'), GREATEST(%(now)s, coalesce(p.asked_at + make_interval(secs => %(every)s),"
    " %(now)s)))"
)
MARK: LiteralString = (
    "UPDATE hub.covered_pull p SET due_at = "
    + _SOON
    + " WHERE p.repo_id = %(repo)s AND p.state = 'open' AND p.number = ANY(%(numbers)s)"
)
MARK_HEAD: LiteralString = (
    "UPDATE hub.covered_pull p SET due_at = "
    + _SOON
    + " WHERE p.repo_id = %(repo)s AND p.state = 'open' AND p.head_sha = %(head)s"
)
MARK_INVALID: LiteralString = (
    "WITH kept AS MATERIALIZED (SELECT p.id FROM hub.covered_pull p WHERE p.repo_id = ANY(%(repos)s)"
    " AND p.state = 'open' AND 'invalid' IN (p.review1_result, p.review2_result) ORDER BY p.id FOR NO KEY UPDATE OF p)"
    " UPDATE hub.covered_pull p SET due_at = " + _SOON + " FROM kept WHERE p.id = kept.id"
)
"""The open pull requests whose stored review is `invalid` (ranges of `covered_pull_open`), the rows taken in the order of
their IDs as `refresh` names them."""
DUE: LiteralString = (
    "SELECT p.repo_id, p.number FROM hub.covered_pull p WHERE p.org_id = %(org)s AND p.state = 'open'"
    " AND p.due_at <= %(now)s AND p.repo_id = ANY(%(repos)s) ORDER BY p.due_at, p.id LIMIT %(limit)s"
)
CLAIM: LiteralString = (
    "WITH claimed AS (UPDATE hub.covered_pull SET asked_at = %(now)s, due_at = %(again)s WHERE repo_id = %(repo)s"
    " AND number = %(number)s AND state = 'open')"
    " SELECT c.github_id, (SELECT p.generation FROM hub.covered_pull p WHERE p.repo_id = c.id"
    " AND p.number = %(number)s) FROM hub.covered_repo c WHERE c.id = %(repo)s"
)
"""Claim the open pull request and answer GitHub's ID its repository's row keeps and the `generation` of its row, open
or ended, in one statement: the claim does not change them. No `generation`: the hub does not hold the pull request."""
ENDED: LiteralString = (
    "SELECT c.github_id, p.generation FROM hub.covered_pull p JOIN hub.covered_repo c ON c.id = p.repo_id"
    " WHERE p.repo_id = %(repo)s AND p.number = %(number)s AND p.state <> 'open'"
)
"""The same of a pull request the hub holds as ended, without a write: no row for one that is open (`claim_ended`)."""
OPEN: LiteralString = (
    "SELECT p.number, p.updated_at, p.head_sha, p.mergeable, p.mergeable_current, p.rollup, p.comments,"
    " p.read_at IS NOT NULL FROM hub.covered_pull p WHERE p.repo_id = %s AND p.state = 'open'"
)


def soon(before: Mapping[str, Any] | None, now: datetime) -> datetime:
    """When GitHub may be asked next for a pull request a delivery changed (`MARK` for one row at hand)."""
    asked = None if before is None else before["asked_at"]
    at = now if asked is None else max(now, asked + timedelta(seconds=READ_SECONDS))
    due = None if before is None else before["due_at"]
    return at if due is None else min(at, due)


def mark(connection: Any, repo: Repo, numbers: Collection[int], now: datetime) -> None:
    """The pull requests are due for a full read (module docstring)."""
    if numbers:
        asked = {"repo": repo.id, "numbers": sorted(numbers), "now": now, "every": READ_SECONDS}
        connection.execute(MARK, asked)


def mark_head(connection: Any, repo: Repo, head_sha: str, now: datetime) -> None:
    """The open pull requests with this head are due: one of its checks changed."""
    connection.execute(MARK_HEAD, {"repo": repo.id, "head": head_sha, "now": now, "every": READ_SECONDS})


def mark_invalid(connection: Any, repos: Collection[UUID], now: datetime) -> int:
    """The open pull requests of `repos` with an `invalid` review are due for a full read (`MARK_INVALID`); how many."""
    asked = {"repos": list(repos), "now": now, "every": READ_SECONDS}
    return int(connection.execute(MARK_INVALID, asked).rowcount)


def due(
    connection: Any, org_id: UUID | str, repos: Collection[UUID], now: datetime, limit: int
) -> list[tuple[UUID, int]]:
    """The pull requests of `repos` that are due, the longest waiting first."""
    asked = {"org": org_id, "repos": list(repos), "now": now, "limit": limit}
    return [(cast(UUID, repo), int(number)) for repo, number in connection.execute(DUE, asked).fetchall()]


class Claim(NamedTuple):
    """What a read knows of the stored pull request when GitHub is asked (`claim`)."""

    again: datetime
    """When it is due again unless the read is written."""
    generation: int = 0
    """The turn of the `pull_request` delivery that wrote the row last (`turn`, `delivery`), 0 for a row no delivery
    wrote and for one the hub does not hold. A delivery that comes while GitHub answers gives the row a new one, so the
    answer finds another number and is not written: GitHub's `updated_at` has the precision of a second and does not
    tell the two apart."""
    github_id: int | None = None
    """GitHub's ID the repository's row kept when the read was claimed, None while it had none. The answer is of that
    repository: where the row keeps another ID when the answer is written, another repository took the name
    meanwhile, and nothing of the answer is stored (`same`). The `generation` does not tell this: the rows of the
    repository before are set back to 0 (`OTHER`), the number of a row no delivery wrote."""


def _claimed(row: Any, again: datetime) -> Claim:
    ident, generation = (None, None) if row is None else row
    return Claim(again, 0 if generation is None else int(generation), None if ident is None else int(ident))


def claim(connection: Any, repo: Repo, number: int, now: datetime) -> Claim:
    """GitHub is asked for the pull request now; what the answer is compared with when it is written (`Claim`)."""
    again = now + timedelta(seconds=CLAIM_SECONDS)
    row = connection.execute(CLAIM, {"repo": repo.id, "number": number, "now": now, "again": again}).fetchone()
    return _claimed(row, again)


def claim_ended(connection: Any, repo: Repo, number: int, now: datetime) -> Claim | None:
    """GitHub is asked now whether a pull request the hub holds as ended is open again (`reader._read_ended`): the
    claim of that read, None where the row is open by now or is not held. Nothing is written: an ended row has no next
    read to claim, and one that was opened again since it was chosen keeps the read that is due for it, which the
    claim of an open row would put off by `CLAIM_SECONDS`. The claim's `again` is `now`, a time no open row keeps as
    its next read."""
    row = connection.execute(ENDED, {"repo": repo.id, "number": number}).fetchone()
    return None if row is None else _claimed(row, now)


@dataclass(frozen=True)
class Open:
    """The stored values the reconciliation compares with GitHub's list."""

    number: int
    updated_at: datetime
    head_sha: str
    mergeable: str | None
    mergeable_current: bool
    rollup: str | None
    comments: int
    read: bool


def open_pulls(connection: Any, repo: Repo) -> dict[int, Open]:
    return {row[0]: Open(*row) for row in connection.execute(OPEN, (repo.id,)).fetchall()}


# ------------------------------------------------------------------------------------------------- a read of GitHub

OUTSIDE: LiteralString = (
    "SELECT q.id, c.name_taken_at FROM hub.pull_record_pull q LEFT JOIN hub.covered_repo c ON c.id = %s"
    " WHERE q.org_id = %s AND q.repo = %s AND q.number = %s"
)
"""The platform's row of the pull request's records, which names it by the repository's name, and since when that name
is the covered repository's (`SINCE`): a record from before is one of the repository that had the name."""
_ROLLUP = re.compile(r"[A-Z_]{1,32}")
MERGE_STATES = {"MERGEABLE": "clean", "CONFLICTING": "conflict"}


def rollup_of(value: str | None) -> str | None:
    """GitHub's rollup state as the row keeps it."""
    return value if value is not None and _ROLLUP.fullmatch(value) else None


def reviews(
    connection: Any, repo: Repo, pull: Pull, comments: Iterable[Comment], *, classes: bool = False
) -> dict[str, Any]:
    """The review columns of a read (module docstring). A review record from before the repository took its name is
    one of the repository that had the name and does not count, also at the same head (`OUTSIDE`). `classes` is the
    switch `finding_classes`, with which a comment is read as the core repositories read it (ADR-2294): a Review 2 that
    counts its merge blockers is `invalid` without it."""
    from agent_hub.records import outside  # noqa: PLC0415 - the records import the pulls area

    model = core.review2_model(repo.full_name, pull.base)
    read = [(comment, a38_reviews.read_comment_once(comment.body, classes=classes)) for comment in comments]
    of_comments = [(comment, review) for comment, review in read if review is not None]
    row = None
    if outside.kept():
        row = connection.execute(OUTSIDE, (repo.id, repo.org_id, repo.full_name, pull.number)).fetchone()
    records = [] if row is None else connection.execute(outside.REVIEWS, (row[0], pull.head_sha)).fetchall()
    since = None if row is None else row[1]
    records = [record for record in records if since is None or record[3] >= since]
    values: dict[str, Any] = {}
    for run in (1, 2):
        result, head = _of_comments(of_comments, run, model)
        for of_run, blockers, models, _at in records:
            if of_run == run:
                held = run == 1 or model is None or model in (models or ())
                result, head = (("defects" if blockers else "no_defect") if held else None), pull.head_sha
        values |= {f"review{run}_result": result, f"review{run}_head_sha": head if result is not None else None}
    return values


def _of_comments(
    reviewed: Sequence[tuple[Comment, a38_reviews.Review]], run: int, model: str | None
) -> tuple[str | None, str | None]:
    """The result and head of the newest review comment of a run; none for a Review 2 of another model than the
    policy's (`agent_hub.pulls.store.counted_review`)."""
    own = [(comment, review) for comment, review in reviewed if review.run == run]
    if not own:
        return None, None
    comment, review = max(own, key=lambda pair: (pair[0].at, pair[0].comment_id))
    if run == 2 and not core.counted_review(review, model):
        return None, None
    newest = ReviewComment(comment.comment_id, review.run, review.head, review.result, comment.at)
    return newest.result, newest.head


NO_CHECKS: Mapping[str, Any] = {"ci": "none", "rollup": None, "mergeable": None, "mergeable_current": False}
"""What a head has before GitHub was asked for it."""
STALE: LiteralString = (
    "UPDATE hub.covered_pull SET asked_at = %(asked)s, due_at = LEAST(CASE WHEN due_at = %(again)s THEN NULL"
    " ELSE due_at END, %(later)s) WHERE repo_id = %(repo)s AND number = %(number)s AND state = 'open'"
)
"""A read that is older than the stored state wrote nothing: the pull request is read again after `READ_SECONDS`, or
when a delivery asked for it meanwhile (`LEAST` passes over the null of a claim nothing followed)."""


def overtaken(before: Mapping[str, Any] | None, claim: Claim) -> bool:
    """Whether a `pull_request` delivery wrote the row since the read was claimed: its `generation` is no longer the
    claim's. So it is for a row that came with a delivery while the first read of the pull request ran. It says nothing
    of a delivery from before the claim (`write_unread`, `mark`)."""
    return before is not None and before["generation"] != claim.generation


def write_read(
    connection: Any, repo: Repo, pull: Pull, *, asked: datetime, claim: Claim, now: datetime, classes: bool = False
) -> bool:
    """Store a full read GitHub was asked for at `asked`, its review comments by `classes` (`reviews`). Its next read is
    none, unless one was asked for since (`due_at` is no longer the claim's `again`) or GitHub still works out the merge
    state: then once after `READ_SECONDS` and every `CLAIM_SECONDS` from there on.

    A delivery that came while GitHub answered may hold a newer state than the answer: one that closed the pull request,
    or one with a new head. The answer is the older one when a delivery wrote the row since the claim (`overtaken`),
    whatever the two say of `updated_at`, which has the precision of a second; and when its `updated_at` is before the
    stored one, as a delivery is (`agent_hub.pulls.covered.delivery`). Nothing of it is written then, so no closed pull
    request comes back and no head goes back; an open one is read again (`STALE`).

    False, with nothing written at all, where the repository's row keeps another GitHub ID than when the read was
    claimed (`Claim.github_id`): the answer is of the repository that had the name before. The row of the repository
    is held first (`hold`, module docstring)."""
    again = claim.again
    if not same(hold(connection, repo), claim.github_id):
        return False
    before = found(connection, repo, pull.number)
    if before is not None and (overtaken(before, claim) or before["updated_at"] > pull.updated_at):
        later = asked + timedelta(seconds=READ_SECONDS)
        given = {"repo": repo.id, "number": pull.number, "asked": asked, "again": again, "later": later}
        connection.execute(STALE, given)
        connection.execute(READ, (now, repo.id))
        return True
    merge = MERGE_STATES.get(pull.mergeable)
    counted = [
        derive.CheckRow(check.kind, check.workflow, check.name, check.github_id, check.conclusion)
        for check in pull.checks
        if derive.counts_as_check(check.kind, check.name)
    ]
    values: dict[str, Any] = {
        "title": pull.title,
        "author": pull.author,
        "draft": pull.draft,
        "labels": list(pull.labels),
        "state": pull.state,
        "base": pull.base,
        "head": pull.head,
        "head_sha": pull.head_sha,
        "created_at": pull.created_at,
        "updated_at": pull.updated_at,
        "merged_at": pull.merged_at,
        "closed_at": pull.closed_at,
        "mergeable": merge or (None if before is None else before["mergeable"]),
        "mergeable_current": merge is not None,
        "ci": derive.rollup(derive.counted_results(counted))[0],
        "rollup": rollup_of(pull.rollup),
        "comments": pull.comment_count,
        **reviews(connection, repo, pull, pull.comments, classes=classes),
        "read_at": now,
        "asked_at": asked,
    }
    waits = before is not None and before["read_at"] is not None and not before["mergeable_current"]
    later = asked + timedelta(seconds=CLAIM_SECONDS if waits else READ_SECONDS)
    due_at = None if merge is not None else later
    since = None if before is None or before["due_at"] == again else before["due_at"]
    values["due_at"] = min((at for at in (due_at, since) if at is not None), default=None)
    put(connection, repo, pull.number, values, before=before, now=now)
    connection.execute(READ, (now, repo.id))
    return True


class Unread(IntEnum):
    """What `write_unread` found of the pull request whose full read failed; false only for `ABSENT`."""

    ABSENT = 0
    """The hub holds nothing of it and the list said nothing it can store."""
    STORED = 1
    """The hub holds it: with its stored state, or with what the list says."""
    OVERTAKEN = 2
    """The hub holds it as ended by a delivery that is newer than the list that names it open: the stored state stays,
    and only a fresh list can say whether it was reopened since (`write_again`)."""
    OTHER = 3
    """The repository's row keeps another GitHub ID than the failed read was asked with: another repository took the
    name, and nothing of this read or of its list is stored."""


def write_unread(
    connection: Any,
    repo: Repo,
    number: int,
    listed: Pull | None,
    *,
    asked: datetime,
    now: datetime,
    claim: Claim | None = None,
    mark: int | None = None,
) -> Unread:
    """The full read GitHub was asked for at `asked` failed; what the hub holds of the pull request (`Unread`). A stored
    one keeps its state, with a merge state that is not current, so it is never shown as ready. One the hub does not
    hold gets what GitHub's list says of it (`listed`), without a check or a review, like a new one of a delivery. So
    does one the hub holds as ended that GitHub lists as open again (reopened), unless the stored state is the newer
    one: its repository would count as read completely without it. The stored state is the newer one

    - when its `updated_at` is the later;
    - when a delivery wrote the row after the list was asked for: its `generation` is above the `mark` the
      reconciliation drew before its list request (`turn`). The claim of the failed read does not tell this: a delivery
      that came after the list and before the claim is inside the claim already;
    - when a delivery wrote the row since the failed read was claimed (`claim`, `overtaken`).

    In the last two the list is the older word also at the same `updated_at`, which has the precision of a second
    (`Unread.OVERTAKEN`). A pull request that was reopened without a delivery between has no such row and is open
    again. It is read again `CLAIM_SECONDS` after `asked`.

    Nothing is stored where the repository's row, held first (`hold`), keeps another GitHub ID than the read was
    asked with - the claim's, or the one the pass read with the row for a read that failed before its claim
    (`Unread.OTHER`)."""
    if not same(hold(connection, repo), repo.github_id if claim is None else claim.github_id):
        return Unread.OTHER
    before = found(connection, repo, number)
    names_open = before is not None and before["state"] != "open" and listed is not None and listed.state == "open"
    newer = names_open and before is not None and listed is not None and listed.updated_at >= before["updated_at"]
    after_list = before is not None and mark is not None and before["generation"] > mark
    late = after_list or (before is not None and claim is not None and overtaken(before, claim))
    if before is not None and not (newer and not late):
        if before["mergeable_current"]:
            put(connection, repo, number, {"mergeable_current": False}, before=before, now=now)
        return Unread.OVERTAKEN if newer and late else Unread.STORED
    if listed is None:
        return Unread.ABSENT
    unknown: dict[str, Any] = {}
    if before is not None:  # reopened: a new head has no check yet, and the merge state is of before it ended
        unknown = dict(NO_CHECKS) if before["head_sha"] != listed.head_sha else {"mergeable_current": False}
    values: dict[str, Any] = {
        **unknown,
        "title": listed.title,
        "author": listed.author,
        "draft": listed.draft,
        "labels": list(listed.labels),
        "state": listed.state,
        "base": listed.base,
        "head": listed.head,
        "head_sha": listed.head_sha,
        "created_at": listed.created_at,
        "updated_at": listed.updated_at,
        "merged_at": None,
        "closed_at": None,
        "asked_at": asked,
        "due_at": asked + timedelta(seconds=CLAIM_SECONDS),
    }
    put(connection, repo, number, values, before=before, now=now)
    return Unread.STORED


AGAIN: LiteralString = "UPDATE hub.covered_repo SET due_at = %s WHERE id = %s AND state = 'covered'"


def write_again(connection: Any, repo: Repo, due_at: datetime) -> None:
    """The list of the repository's reconciliation was older than a delivery (`Unread.OVERTAKEN`): it is due again from
    `due_at`, the start of that reconciliation, so the next pass compares it anew whatever its lane says."""
    connection.execute(AGAIN, (due_at, repo.id))


READ: LiteralString = "UPDATE hub.covered_repo SET read_at = %s WHERE id = %s AND state = 'covered'"
"""GitHub answered a read of one pull request. It says nothing of a failed read of the repository's list, which only the
next answered list takes back (`LISTED`), and nothing of whether the count is current (`RECONCILED`)."""
GONE: LiteralString = (
    "UPDATE hub.covered_pull SET state = 'closed', closed_at = %(now)s, changed_at = %(now)s, read_at = %(now)s,"
    " due_at = NULL, merge_ready = false WHERE repo_id = %(repo)s AND number = %(number)s AND state = 'open'"
    " AND due_at IS NOT DISTINCT FROM %(again)s AND generation = %(generation)s"
)


def write_gone(connection: Any, repo: Repo, number: int, *, claim: Claim, now: datetime) -> bool:
    """GitHub answered that it has no such pull request (moved with its repository, or removed): it is open no more.
    Not when something came for it since the read was claimed - `due_at` is no longer the claim's `again`, or a
    delivery wrote the row (`generation` is no longer the claim's): a delivery may have stored a newer state than this
    answer, so the read that delivery made due decides (`delivery`, `soon`).

    False, with nothing written, where the repository's row, held first (`hold`), keeps another GitHub ID than when
    the read was claimed: the answer says nothing of the repository that has the name now."""
    if not same(hold(connection, repo), claim.github_id):
        return False
    values = {"repo": repo.id, "number": number, "now": now, "again": claim.again, "generation": claim.generation}
    connection.execute(GONE, values)
    return True


LISTED: LiteralString = (
    "WITH old AS (SELECT c.github_id FROM hub.covered_repo c WHERE c.id = %(id)s FOR NO KEY UPDATE)"
    " UPDATE hub.covered_repo c SET github_id = %(github_id)s, private = %(private)s,"
    " default_branch = coalesce(%(default_branch)s, c.default_branch), state = 'covered', read_at = %(now)s,"
    " read_error = NULL, read_failure = NULL,"
    " archive_told_at = CASE WHEN c.github_id <> %(github_id)s THEN NULL ELSE c.archive_told_at END,"
    " name_taken_at = CASE WHEN c.github_id <> %(github_id)s THEN %(now)s ELSE c.name_taken_at END"
    " FROM old WHERE c.id = %(id)s AND c.state IN ('covered', 'forbidden')"
    " AND (c.github_id IS NULL OR c.github_id = %(github_id)s OR c.github_id = %(was)s::bigint)"
    " RETURNING old.github_id"
)
"""The facts of the repository GitHub answered, and GitHub's ID the row kept before. With another ID the word of a
`repository` delivery of the repository that had the name before is no word of this one, and the row keeps from when
on the name is this repository's (`name_taken_at`, `SINCE`).

Nothing is written where the row keeps an ID that is neither the answer's nor the one the reader's pass read with the
row (`was`, `Repo.github_id`): the job `pulls.covered_repos` wrote it since, from a list of the installations that may
be newer than this answer, which GitHub was asked for before. An answer of the repository that had the name before
would otherwise take the newer ID back and end the pull requests of the one that has it now."""
OTHER: LiteralString = (
    "UPDATE hub.covered_pull p SET state = CASE WHEN p.state = 'open' THEN 'closed' ELSE p.state END,"
    " closed_at = coalesce(p.closed_at, %(now)s), updated_at = 'epoch'::timestamptz, generation = 0, due_at = NULL,"
    " merge_ready = false, changed_at = %(now)s, mergeable = NULL, mergeable_current = false, ci = 'none',"
    " rollup = NULL, comments = 0, review1_result = NULL, review1_head_sha = NULL, review1_on_head = false,"
    " review2_result = NULL, review2_head_sha = NULL, review2_on_head = false, platform = false,"
    " responsible_task = NULL"
    " FROM hub.covered_repo c WHERE c.id = p.repo_id"
    " AND c.org_id = %(org)s AND c.full_name = ANY(%(names)s)"
    " AND (p.state = 'open' OR p.updated_at > 'epoch'::timestamptz OR p.platform OR p.responsible_task IS NOT NULL)"
)
"""Another repository took the name of each of `names`, by GitHub's ID: the pull requests the hub holds under the name
are those of the repository that had it before. Each is ended and steps behind every answer GitHub gives of the new
repository - its `updated_at` is 1970 and its `generation` 0, as of a row GitHub was never asked for - so the pull
request of the same number there is written by its first delivery or read, whatever time the old row had.
Its checks, merge state and reviews go with it: the pull request of the same number in the new repository inherits
none of them, also with the same head (the same commits pushed to a repository created anew).
Nor does it inherit who created the pull request of before and which task answered for it: `platform` and
`responsible_task` go as well. Other tables say both by the repository's name (`created`, `TASKS`), and what they said
before the name was taken was said of the repository before, so it is not taken in again (`SINCE`, which the write of
the new ID sets in the same transaction: `LISTED`, `repos.KEEP`). A registration from then on is one of the repository
that has the name and counts as everywhere."""


def write_other(connection: Any, org_id: UUID, names: Collection[str], now: datetime) -> None:
    """The repositories `names` of the organization are others than before, by GitHub's ID (`OTHER`)."""
    if names:
        connection.execute(OTHER, {"org": org_id, "names": sorted(names), "now": now})


INCOMPLETE: LiteralString = (
    "UPDATE hub.covered_repo SET incomplete_since = coalesce(incomplete_since, %(started)s) WHERE id = %(id)s"
    " AND state = 'covered'"
)
RECONCILED: LiteralString = (
    "UPDATE hub.covered_repo SET reconciled_at = %(started)s, incomplete_since = NULL,"
    " interval_seconds = %(interval)s, due_at = %(due)s WHERE id = %(id)s AND state = 'covered'"
    " AND (%(github_id)s::bigint IS NULL OR github_id IS NULL OR github_id = %(github_id)s::bigint) RETURNING id"
)
"""Not where the row keeps another GitHub ID than the reconciliation's list named: that list is of the repository that
had the name before, and the one that has it now is not read yet (`write_reconciled`)."""
REFUSED: LiteralString = (
    "UPDATE hub.covered_repo SET state = CASE WHEN %(error)s = 'forbidden' THEN 'forbidden' ELSE 'not_installed' END,"
    " read_at = %(now)s, read_error = %(error)s, read_failure = NULL, interval_seconds = 1800, due_at = %(due)s"
    " WHERE id = %(id)s AND state IN ('covered', 'forbidden')"
    " AND (%(github_id)s::bigint IS NULL OR github_id IS NULL OR github_id = %(github_id)s::bigint)"
)
"""Not where the row keeps another GitHub ID than the refused read asked: another repository took the name while
GitHub answered, and the refusal is none of that one (`write_refused`). The statement compares the ID as it writes, so
under the lock of the row."""
FAILED: LiteralString = "UPDATE hub.covered_repo SET read_failure = %(code)s, due_at = %(due)s WHERE id = %(id)s"
PAUSED: LiteralString = (
    "WITH held AS MATERIALIZED (SELECT c.id FROM hub.covered_repo c WHERE c.org_id = %(org)s AND c.state = 'covered'"
    " AND c.reconciled_at IS NULL"
    " AND (c.id = ANY(%(held)s::uuid[])) <> (c.read_failure IS NOT DISTINCT FROM 'rate_limited')"
    ' ORDER BY c.full_name COLLATE "C" FOR NO KEY UPDATE OF c)'
    " UPDATE hub.covered_repo u SET read_failure = CASE WHEN u.id = ANY(%(held)s::uuid[]) THEN 'rate_limited' END"
    " FROM held WHERE u.id = held.id"
)
"""The repositories of one organization whose mark of the budget changes, taken in the order of their names first and
written then (`created.KEEP_REPO` says why by the bytes). An update alone takes the rows as it finds them: it could
hold the row of a later name and wait for an earlier one, which a batch of the job `pulls.covered_repos` holds while
it waits for the later one (`repos.note`). A row another writer changed meanwhile is looked at again under its lock."""


def write_listed(
    connection: Any, repo: Repo, *, github_id: int, private: bool, default_branch: str | None, now: datetime
) -> bool | None:
    """GitHub answered the first page of the repository's open pull requests, with these facts of it. Where the row
    kept another GitHub ID, another repository took the name: the pull requests held under it are ended (`OTHER`),
    and the answer is true. The hub then holds no pull request of the repository that has the name now.

    None where nothing was written: the row is read no more, or it keeps an ID another writer gave it since the pass
    read it (`LISTED`). The caller then stores nothing of this answer, and the repository stays due."""
    values = {"id": repo.id, "github_id": github_id, "private": private, "default_branch": default_branch, "now": now}
    row = connection.execute(LISTED, {**values, "was": repo.github_id}).fetchone()
    if row is None:
        return None
    other = row[0] is not None and int(row[0]) != github_id
    if other:
        write_other(connection, repo.org_id, [repo.full_name], now)
    return other


def write_incomplete(connection: Any, repo: Repo, started: datetime) -> None:
    """GitHub's list of the reconciliation begun at `started` names pull requests the hub does not hold yet: until each
    is stored (`write_reconciled`) the repository has no current count, whatever the hub read of it before and also
    after a restart, which forgets what waits. The time of the first such reconciliation stays."""
    connection.execute(INCOMPLETE, {"id": repo.id, "started": started})


def write_reconciled(
    connection: Any, repo: Repo, started: datetime, interval: int, *, github_id: int | None = None
) -> bool:
    """Every open pull request of the reconciliation begun at `started` is stored; its next one follows the lane. The
    count is current from here on, for as long as `repos.COUNTABLE` says.

    `github_id` is GitHub's ID of the repository whose list that reconciliation read. False, with nothing written,
    where the row keeps another one by now (`RECONCILED`) or is covered no more: the repository stays as the writer of
    the new ID left it, due and without a complete reconciliation."""
    due_at = started + timedelta(seconds=interval)
    values = {"id": repo.id, "started": started, "interval": interval, "due": due_at, "github_id": github_id}
    return connection.execute(RECONCILED, values).fetchone() is not None


def write_refused(connection: Any, repo: Repo, error: str, now: datetime, *, github_id: int | None = None) -> bool:
    """GitHub does not show the repository (`graphql.repository_error`): it is shown as not readable. `github_id` is
    GitHub's ID of the repository the refused read asked, the claim's or the one the pass read with the row. False,
    with nothing written, where the row keeps another one by now (`REFUSED`) or is read no more."""
    due_at = now + timedelta(seconds=1800)
    values = {"id": repo.id, "error": error, "now": now, "due": due_at, "github_id": github_id}
    return bool(connection.execute(REFUSED, values).rowcount)


def write_failed(connection: Any, repo: Repo, code: str, now: datetime) -> None:
    """A read of the repository failed (`code` of the App client, every kind of `core.FAILURES`; any other one is an
    invalid answer): the repository has no current count until its list is read."""
    known = code if code in core.FAILURES else "invalid_answer"
    due_at = now + timedelta(seconds=CLAIM_SECONDS)
    connection.execute(FAILED, {"id": repo.id, "code": known, "due": due_at})


def write_paused(connection: Any, org_id: UUID | str, held: Collection[UUID]) -> None:
    """The budget holds the reader before the first complete reconciliation of the repositories `held`, and of no other
    one of the organization any more: `rate_limited`, the one failure `write_failed` never gets, since a held read is no
    failed one. A repository that was read once shows a pause by the age of its count."""
    connection.execute(PAUSED, {"org": org_id, "held": list(held)})


# --------------------------------------------------------------------------------------- what other tables say of them

TASKS: LiteralString = (
    "UPDATE hub.covered_pull u SET responsible_task = f.task FROM (SELECT p.id, coalesce("
    "(SELECT q.task_id FROM hub.pull_record_pull q WHERE q.org_id = p.org_id AND q.repo = c.full_name"
    " AND q.number = p.number AND COALESCE(q.registered_at, q.head_at) >= " + SINCE + "),"
    " (SELECT l.task_id FROM hub.pr_link_pull n JOIN hub.pr_link l ON l.wg_id = n.wg_id AND l.epoch = n.epoch"
    " AND l.tag = n.tag WHERE n.repo = c.full_name AND n.number = p.number AND n.org_id = p.org_id"
    " AND l.outcome IS NULL AND n.named_at >= " + SINCE + " ORDER BY l.created_at DESC, l.task_id LIMIT 1),"
    " (SELECT (array_agg(z.id))[1] FROM (SELECT t.id FROM hub.task t WHERE t.org_id = p.org_id AND t.id BETWEEN"
    " CASE WHEN p.title ~ '^[0-9a-f]{8} - ' THEN (left(p.title, 8) || '-0000-0000-0000-000000000000')::uuid END"
    " AND CASE WHEN p.title ~ '^[0-9a-f]{8} - ' THEN (left(p.title, 8) || '-ffff-ffff-ffff-ffffffffffff')::uuid END"
    " LIMIT 2) z HAVING count(*) = 1)) AS task"
    " FROM hub.covered_pull p JOIN hub.covered_repo c ON c.id = p.repo_id WHERE p.id = ANY(%(ids)s)) f"
    " WHERE u.id = f.id AND u.responsible_task IS DISTINCT FROM f.task"
)
"""The responsible task of the pull requests (module docstring), each source one probe of its key per row; the title
rule is that of `agent_hub.pulls.tasks.title_task`. A registration and a link name the pull request by the
repository's name: one from before the repository took the name is of the pull request with that number in the
repository before and says nothing here (`SINCE`; `named_at` is when the link got the name). The time of the newest
registration of a row is `head_at`, or `registered_at` while a session's read alone names the head and `head_at` is
1970 (`agent_hub.records.outside`, `_REGISTERED`). The title is the pull request's own."""
RECORDED: LiteralString = (
    "UPDATE hub.covered_pull p SET due_at = "
    + _SOON
    + " FROM hub.covered_repo c, hub.pull_record_pull q WHERE p.id = ANY(%(ids)s) AND c.id = p.repo_id"
    " AND q.org_id = p.org_id AND q.repo = c.full_name AND q.number = p.number AND p.due_at IS NULL"
    " AND (SELECT max(x.at) FROM hub.pull_record x WHERE x.pull_id = q.id AND x.head_sha = p.head_sha"
    " AND x.kind IN ('review', 'carried_review')) > p.asked_at"
)
"""The pull requests whose head got a review record since GitHub was last asked: the next read takes it over."""
PAGES: LiteralString = (
    "SELECT p.id FROM hub.covered_repo c JOIN hub.covered_pull p ON p.repo_id = c.id AND p.state = 'open'"
    " WHERE c.org_id = %s AND (c.state = 'covered' OR (p.platform AND c.state <> 'retired')) ORDER BY p.id"
)


def refresh(context: Any, org_id: UUID) -> None:
    """Take over what the links, tasks and review records of the platform say of the open pull requests, `PAGE` per
    transaction; the review records only while the hub keeps them (`outside.kept`)."""
    from agent_hub.records import outside  # noqa: PLC0415 - the records import the pulls area

    with transaction(context.pool) as connection:
        ids = [row[0] for row in connection.execute(PAGES, (org_id,)).fetchall()]
    for start in range(0, len(ids), PAGE):
        asked = {"ids": ids[start : start + PAGE]}
        with transaction(context.pool) as connection:
            connection.execute(TASKS, asked)
            if outside.kept():
                connection.execute(RECORDED, {**asked, "now": context.clock(), "every": READ_SECONDS})
