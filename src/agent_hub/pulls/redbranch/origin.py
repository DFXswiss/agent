"""Where a cause of a red branch came in (ADR-4679): the first commit with it, the last one without it, and the pull
requests merged between them.

The way back goes over `hub.core_branch_head`, from each head to the one a plain push named before it. It ends at the
first head that a green verdict proved free of this kind of cause (`hub.core_branch_head.green_kinds`) or whose last
verdict ruled it out. A head that left the kind open (`hub.core_branch_head.unsure`: behind a stopped run, behind a red
list, with a list the hub could not read) proves nothing, also where it was green so, and the way goes past it. Where
the hub does not know the head before - a forced push, a delivery that got lost, a head from before this record - it
ends without a last good commit, and then nothing is said about the pull requests either: a wrong name would be worse
than none.

A head on the way that had a cause of the same kind need not have had this one. Its own checks tell (`rules.has`): where
those that named the cause passed it is the last good commit, where they failed the same way the cause is that old, and
else it says nothing. The hub keeps no rows of an earlier head, so for rows the checks of their lists tell
(`rules.has_rows`): where all of them passed no such row failed, and where one failed it is the cause only if the hub
knows no row of it. Beside that the caller may know a head without the rows (`Sought.without`).

No commit brought a cause that began on a commit that was green before, nor rows of the lists that all expired while a
good commit stood, on whatever head the hub noticed them: `first_red_sha` is null and `pulls` empty. No pull request
stops a runner, so a cause of the infrastructure names none.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from itertools import takewhile
from typing import Any, LiteralString
from uuid import UUID

from agent_hub.pulls.derive import ROLLUP_KINDS
from agent_hub.pulls.redbranch import rules
from agent_hub.pulls.redbranch.rules import INFRASTRUCTURE, ROWS

STEPS = 200
"""The most heads the way back goes over, and so the most pull requests a cause names."""

_GOOD: LiteralString = (
    "((h.green_at IS NOT NULL AND CASE WHEN h.green_kinds IS NOT NULL THEN %(kind)s = ANY(h.green_kinds)"
    " ELSE %(kind)s::text <> 'rows' OR (h.kinds = '{}' AND NOT 'rows' = ANY(h.unsure)) END)"
    " OR COALESCE(NOT %(kind)s = ANY(h.kinds) AND NOT %(kind)s = ANY(h.unsure), false)"
    " OR (COALESCE(h.head_sha = %(without)s::text, false)"
    " AND NOT (%(kind)s::text = 'rows' AND 'rows' = ANY(h.unsure))))"
)
"""Whether a head was free of the cause: a green verdict proved it free of this kind, whatever a later one named, its
last verdict rules the kind out, or the caller knows it as free of it, for rows only where its verdict left none open:
the hub read their lists there. A green verdict leaves only the rows open, so where the release before wrote it without
the kinds it proved (`green_kinds` null) it counts for the rows only while it is still the last one."""
CHAIN: LiteralString = (
    "WITH RECURSIVE chain AS ("
    "SELECT h.head_sha, h.before_sha, h.seen_at, h.green_at, " + _GOOD + " AS good, 0 AS step"
    " FROM hub.core_branch_head h WHERE h.branch_id = %(branch)s AND h.head_sha = %(head)s"
    " UNION ALL SELECT h.head_sha, h.before_sha, h.seen_at, h.green_at, " + _GOOD + ", c.step + 1 FROM chain c"
    " JOIN hub.core_branch_head h ON h.branch_id = %(branch)s AND h.head_sha = c.before_sha"
    " WHERE c.step < %(steps)s AND NOT c.good"
    ") SELECT head_sha, seen_at, green_at, good FROM chain ORDER BY step"
)
"""The head and those before it, up to the first one without the cause `kind`, by the key of the table."""
WAY: LiteralString = (
    "WITH RECURSIVE way AS (SELECT h.head_sha, h.before_sha, h.seen_at, 0 AS step FROM hub.core_branch_head h"
    " WHERE h.branch_id = %(branch)s AND h.head_sha = %(head)s"
    " UNION ALL SELECT h.head_sha, h.before_sha, h.seen_at, w.step + 1 FROM way w"
    " JOIN hub.core_branch_head h ON h.branch_id = %(branch)s AND h.head_sha = w.before_sha"
    " WHERE w.step < %(steps)s) SELECT head_sha, seen_at FROM way"
)
"""The head and up to `steps` known before it, each with when the hub saw it, by the key of the table."""
CHECKS: LiteralString = (
    "SELECT c.head_sha, c.kind, c.workflow, c.name, c.github_id, c.conclusion,"
    " COALESCE(c.completed_at, c.updated_at), c.started_at FROM hub.core_branch b"
    " JOIN hub.core_check c ON c.repo_id = b.repo_id"
    " WHERE b.id = %s AND c.head_sha = ANY(%s::text[]) AND c.kind = ANY(%s::text[])"
)
"""The checks of earlier heads of a branch, by the unique key of the table."""
MERGED: LiteralString = (
    "SELECT p.number, g.merge_sha FROM hub.core_branch b JOIN hub.core_repo r ON r.id = b.repo_id"
    " JOIN hub.core_pull p ON p.repo_id = r.id AND p.state = 'merged' AND p.base = b.name"
    " AND p.merged_at >= %(since)s - interval '1 day'"
    " JOIN hub.gh_pull g ON g.repository_id = r.github_id AND g.number = p.number"
    " AND g.owner = lower(split_part(r.full_name, '/', 1))"
    " WHERE b.id = %(branch)s AND g.merge_sha = ANY(%(heads)s::text[])"
)
"""The pull requests whose merge gave one of the heads, from the mirror rows of the repository's own GitHub owner alone
(`agent_hub.ghmirror.store`, "The binding"): another owner's deliveries name none."""


@dataclass(frozen=True)
class Origin:
    """`pulls` is None where the hub does not know what lies between the two commits; `unnamed` counts the heads there
    whose pull request it does not know, `unjudged` those between them that say nothing about the cause."""

    first_red_sha: str | None
    last_good_sha: str | None = None
    unjudged: int = 0
    pulls: tuple[int, ...] | None = None
    unnamed: int = 0

    def complete(self, kind: str) -> bool:
        """Whether a later delivery can add nothing: no commit brought the cause, or the hub knows all of it."""
        if self.first_red_sha is None:
            return True
        if kind == INFRASTRUCTURE:
            return self.last_good_sha is not None
        return self.pulls is not None and not self.unnamed


@dataclass(frozen=True)
class Rows:
    """What the hub knows of the failing rows of a cause: when each stopped passing, and whether it read every list.
    `checks` are the checks of their lists; `alone`: only they name the cause, and the hub knows no row of it."""

    expired: Sequence[datetime | None] = ()
    known: bool = True
    checks: frozenset[str] = frozenset()
    alone: bool = False


@dataclass(frozen=True)
class Sought:
    """The cause whose origin is asked for: the red checks that named it, on the branch named `branch` whose check
    names `rule` explains, `rows` for a cause `rows`, and a head `without` it the caller knows of."""

    kind: str
    branch: str
    checks: frozenset[str] = frozenset()
    before_lists: bool = False
    rule: rules.Rule | None = None
    rows: Rows | None = None
    without: str | None = None


def way(connection: Any, branch: UUID, head: str) -> set[str] | None:
    """The commits known to lie on the way back from `head`, itself included; None where the way is too long to say."""
    rows = connection.execute(WAY, {"branch": branch, "head": head, "steps": STEPS}).fetchall()
    return None if len(rows) > STEPS else {str(row[0]) for row in rows}


def _merged(connection: Any, branch: UUID, heads: Sequence[Sequence[Any]]) -> tuple[tuple[int, ...], int]:
    """The pull requests whose merge gave one of `heads` (each its commit and when the hub saw it), and the number of
    heads without one."""
    params = {"branch": branch, "heads": [str(row[0]) for row in heads], "since": min(row[1] for row in heads)}
    named = {str(sha): int(number) for number, sha in connection.execute(MERGED, params).fetchall()}
    return tuple(sorted(set(named.values()))), len(heads) - len(named)


def named(connection: Any, branch: UUID, came: Origin) -> Origin | None:
    """`came`, a stored origin with a first red commit, with the pull requests the hub knows by now: a merge may be
    delivered late. It judges nothing anew, so the two commits stay as they are stored; None where the hub no longer
    knows every commit between them."""
    asked = {"branch": branch, "head": came.first_red_sha, "steps": came.unjudged}
    heads = connection.execute(WAY, asked).fetchall()
    if len(heads) <= came.unjudged:
        return None
    pulls, unnamed = _merged(connection, branch, heads)
    return replace(came, pulls=pulls, unnamed=unnamed)


def _said(connection: Any, branch: UUID, heads: Sequence[Sequence[Any]], sought: Sought) -> list[bool | None]:
    """What each of the earlier `heads` (rows of `CHAIN`) says about the cause by its own checks (`rules.has`, for rows
    `rules.has_rows`)."""
    rows = sought.rows
    checks: dict[str, list[rules.Check]] = {}
    asked = (branch, [row[0] for row in heads], list(ROLLUP_KINDS))
    for row in connection.execute(CHECKS, asked).fetchall():
        checks.setdefault(str(row[0]), []).append(rules.Check(*row[1:]))
    found = []
    for row in heads:
        facts = rules.Facts(sought.branch, row[1], checks.get(str(row[0]), []), rule=sought.rule)
        if rows is not None:
            found.append(rules.has_rows(facts, rows.checks, rows.alone))
        else:
            found.append(rules.has(facts, sought.kind, sought.checks, sought.before_lists))
    return found


def find(connection: Any, branch: UUID, head: str, sought: Sought) -> Origin:
    """The origin of the cause `sought` that the head `head` of `branch` has, whose row names its kind already."""
    kind, rows = sought.kind, sought.rows
    asking = {"branch": branch, "head": head, "kind": kind, "steps": STEPS, "without": sought.without}
    chain = connection.execute(CHAIN, asking).fetchall()
    if chain[0][3]:
        return Origin(None, last_good_sha=head, pulls=())
    span = list(takewhile(lambda row: not row[3], chain))
    good = chain[len(span)] if len(span) < len(chain) else None
    oldest = 0
    if len(span) > 1 and (kind != ROWS or (rows is not None and rows.checks)):
        for step, has in enumerate(_said(connection, branch, span[1:], sought), 1):
            if has is False:
                good, span = span[step], span[:step]
                break
            if has:
                oldest = step
    if rows is not None:
        times = [at for at in rows.expired if at is not None]
        if times and len(times) == len(rows.expired) and (good is None or min(times) >= (good[2] or good[1])):
            return Origin(None, last_good_sha=None if good is None else str(good[0]), pulls=())
    # from the oldest head known to have the cause back to the good one: those between say nothing about it, and each
    # of them may have brought it
    asked = span[oldest:]
    first, unjudged = str(asked[0][0]), len(asked) - 1
    last = None if good is None else str(good[0])
    if kind == INFRASTRUCTURE:
        return Origin(first, last, unjudged, pulls=())
    if last is None or (rows is not None and not rows.known and not rows.expired):
        # without the rows nobody can tell an expired one from one a commit brought
        return Origin(first, last, unjudged)
    return Origin(first, last, unjudged, *_merged(connection, branch, asked))
