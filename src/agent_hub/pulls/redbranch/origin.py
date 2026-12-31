"""Where a cause of a red branch came in (ADR-4679): the first commit with it, the last one without it, and the pull
requests merged between them.

The way back goes over `hub.core_branch_head`, from each head to the one a plain push named before it. It ends at the
first head that was green once or whose verdict ruled this kind of cause out. A head that left the kind open
(`hub.core_branch_head.unsure`: behind a stopped run, behind a red list, with a list the hub could not read) proves
nothing, so the way goes past it. Where the hub does not know the head before - a forced push, a delivery that got lost,
a head from before this record - it ends without a last good commit, and then nothing is said about the pull requests
either: a wrong name would be worse than none.

No commit brought a cause that began on a commit that was green before, nor rows of the lists that all expired while a
good commit stood, on whatever head the hub noticed them: `first_red_sha` is null and `pulls` empty. No pull request
stops a runner, so a cause of the infrastructure names none.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import takewhile
from typing import Any, LiteralString
from uuid import UUID

from agent_hub.pulls.redbranch.rules import INFRASTRUCTURE, ROWS

STEPS = 200
"""The most heads the way back goes over, and so the most pull requests a cause names."""

_GOOD: LiteralString = (
    "((h.green_at IS NOT NULL AND NOT (h.kinds = '{}' AND %(kind)s = ANY(h.unsure)))"
    " OR COALESCE(NOT %(kind)s = ANY(h.kinds) AND NOT %(kind)s = ANY(h.unsure), false))"
)
"""Whether a head was free of the cause: green once - unless its last verdict is still that green one and left the kind
open -, or judged without it."""
CHAIN: LiteralString = (
    "WITH RECURSIVE chain AS ("
    "SELECT h.head_sha, h.before_sha, h.seen_at, h.kinds, h.green_at, " + _GOOD + " AS good, 0 AS step"
    " FROM hub.core_branch_head h WHERE h.branch_id = %(branch)s AND h.head_sha = %(head)s"
    " UNION ALL SELECT h.head_sha, h.before_sha, h.seen_at, h.kinds, h.green_at, " + _GOOD + ", c.step + 1 FROM chain c"
    " JOIN hub.core_branch_head h ON h.branch_id = %(branch)s AND h.head_sha = c.before_sha"
    " WHERE c.step < %(steps)s AND NOT c.good"
    ") SELECT head_sha, seen_at, kinds, green_at, good FROM chain ORDER BY step"
)
"""The head and those before it, up to the first one without the cause `kind`, by the key of the table."""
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
    """What the hub knows of the failing rows of a cause: when each stopped passing, and whether it read every list."""

    expired: Sequence[datetime | None] = ()
    known: bool = True


def find(connection: Any, branch: UUID, head: str, kind: str, rows: Rows | None = None) -> Origin:
    """The origin of the cause `kind` first seen on the head `head` of `branch`, whose row names it already; `rows` for
    a cause `rows`."""
    asking = {"branch": branch, "head": head, "kind": kind, "steps": STEPS}
    chain = connection.execute(CHAIN, asking).fetchall()
    if chain[0][4]:
        return Origin(None, last_good_sha=head, pulls=())
    span = list(takewhile(lambda row: not row[4], chain))
    good = chain[len(span)] if len(span) < len(chain) else None
    if kind == ROWS and rows is not None:
        times = [at for at in rows.expired if at is not None]
        if times and len(times) == len(rows.expired) and (good is None or min(times) >= (good[3] or good[1])):
            return Origin(None, last_good_sha=None if good is None else str(good[0]), pulls=())
    # from the oldest head known to have the cause back to the good one: those between say nothing about it, and each
    # of them may have brought it
    asked = span[max((step for step, row in enumerate(span) if kind in (row[2] or ())), default=0) :]
    first, unjudged = str(asked[0][0]), len(asked) - 1
    last = None if good is None else str(good[0])
    if kind == INFRASTRUCTURE:
        return Origin(first, last, unjudged, pulls=())
    if last is None or (kind == ROWS and rows is not None and not rows.known and not rows.expired):
        # without the rows nobody can tell an expired one from one a commit brought
        return Origin(first, last, unjudged)
    heads = [str(row[0]) for row in asked]
    params = {"branch": branch, "heads": heads, "since": min(row[1] for row in asked)}
    named = {str(sha): int(number) for number, sha in connection.execute(MERGED, params).fetchall()}
    return Origin(first, last, unjudged, tuple(sorted(set(named.values()))), len(heads) - len(named))
