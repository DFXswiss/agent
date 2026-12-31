"""Where a cause of a red branch came in (ADR-4679): the first commit with it, the last one without it, and the pull
requests merged between them.

The way back goes over `hub.core_branch_head`, from each head to the one a plain push named before it. It ends at the
first head that was green once or whose verdict did not name this kind of cause. A head with a stopped run or an unclear
cause proves nothing about the others (`SILENT`), so the way goes past it. Where the hub does not know the head
before - a forced push, a delivery that got lost, a head from before this record - it ends without a last good commit,
and then nothing is said about the pull requests either: a wrong name would be worse than none.

A cause that began on a commit that was green before (a row of a list expired) came with no commit: `first_red_sha` is
null, `last_good_sha` that commit, and `pulls` empty.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import takewhile
from typing import Any, LiteralString
from uuid import UUID

from agent_hub.pulls.redbranch.rules import INFRASTRUCTURE, UNCLEAR

STEPS = 200
"""The most heads the way back goes over, and so the most pull requests a cause names."""
SILENT = (INFRASTRUCTURE, UNCLEAR)
"""The kinds of cause that leave open whether a head had another one as well."""

CHAIN: LiteralString = (
    "WITH RECURSIVE chain AS ("
    "SELECT h.head_sha, h.before_sha, h.seen_at, h.kinds, h.green_at, 0 AS step FROM hub.core_branch_head h"
    " WHERE h.branch_id = %(branch)s AND h.head_sha = %(head)s"
    " UNION ALL SELECT h.head_sha, h.before_sha, h.seen_at, h.kinds, h.green_at, c.step + 1 FROM chain c"
    " JOIN hub.core_branch_head h ON h.branch_id = %(branch)s AND h.head_sha = c.before_sha"
    " WHERE c.step < %(steps)s AND c.green_at IS NULL AND (c.kinds IS NULL OR c.kinds && %(past)s::text[])"
    ") SELECT head_sha, seen_at, kinds, green_at FROM chain ORDER BY step"
)
"""The head and those before it, up to the first one without the cause `kind`, by the key of the table."""
MERGED: LiteralString = (
    "SELECT p.number, g.merge_sha FROM hub.core_branch b JOIN hub.core_repo r ON r.id = b.repo_id"
    " JOIN hub.core_pull p ON p.repo_id = r.id AND p.state = 'merged' AND p.base = b.name"
    " AND p.merged_at >= %(since)s - interval '1 day'"
    " JOIN hub.gh_pull g ON g.repository_id = r.github_id AND g.number = p.number"
    " WHERE b.id = %(branch)s AND g.merge_sha = ANY(%(heads)s::text[])"
)
"""The pull requests whose merge gave one of the heads."""


@dataclass(frozen=True)
class Origin:
    """`pulls` is None where the hub does not know what lies between the two commits; `unnamed` counts the heads there
    whose pull request it does not know, `unjudged` those between them that say nothing about the cause."""

    first_red_sha: str | None
    last_good_sha: str | None = None
    unjudged: int = 0
    pulls: tuple[int, ...] | None = None
    unnamed: int = 0


def find(connection: Any, branch: UUID, head: str, kind: str) -> Origin:
    """The origin of the cause `kind` first seen on the head `head` of `branch`, whose row names it already."""
    past = {kind, *SILENT}
    asking = {"branch": branch, "head": head, "past": sorted(past), "steps": STEPS}
    rows = connection.execute(CHAIN, asking).fetchall()
    if rows[0][3] is not None:
        return Origin(None, last_good_sha=head, pulls=())
    span = list(takewhile(lambda row: row[3] is None and (row[2] is None or past & set(row[2])), rows))
    # from the oldest head known to have the cause back to the good one: those between say nothing about it, and each
    # of them may have brought it
    asked = span[max(step for step, row in enumerate(span) if kind in (row[2] or ())) :]
    first = str(asked[0][0])
    if len(span) == len(rows):
        return Origin(first, unjudged=len(asked) - 1)
    heads = [str(row[0]) for row in asked]
    params = {"branch": branch, "heads": heads, "since": min(row[1] for row in asked)}
    named = {str(sha): int(number) for number, sha in connection.execute(MERGED, params).fetchall()}
    return Origin(
        first,
        last_good_sha=str(rows[len(span)][0]),
        unjudged=len(asked) - 1,
        pulls=tuple(sorted(set(named.values()))),
        unnamed=len(heads) - len(named),
    )
