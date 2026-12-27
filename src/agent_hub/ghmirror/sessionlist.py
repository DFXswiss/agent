"""The open pull requests of a repository for `github.list_pull_requests`, answered from the hub's own state (ADR-2032
package S9b, docs/platform/github-request-inventory/session-reads.md section 2.3): GitHub's default question, the open
ones by their creation, of one base branch or of all.

Who is answered, and when reader and projector are current, is `agent_hub.ghmirror.sessionread`'s gate; its anchor is
the repository itself, whose last complete reconciliation listed every open pull request (`hub.core_repo.reconciled_at`,
ADR-1490). **Two witnesses** agree on the whole list, not only on the page, since one pull request more or less moves
every later one: each open pull request of the mirror is open at the reader, and each open one of the reader that the
mirror holds has there the same draft state, head and base, no open reason and no newer change than the reader saw.
Both follow the same deliveries on their own, one a moment before the other: while they differ the answer is
`projecting`, the device asks again shortly, and a difference that stays sends it to GitHub. A pull request from before
the hook, which the mirror does not hold, stands on the reader alone, which found it at GitHub.

A closed pull request and any other order have no such witness: the device asks GitHub for them. Nothing is written.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent_hub.crypto.encoding import format_time
from agent_hub.ghmirror import sessionread

TYPES = ("github.list_pull_requests",)
PER_PAGE_MAX = 100
"""The largest page of GitHub's list."""
PAGE_MAX = 1000
"""The last page the operation names (`contracts/ops/objects.json`, `next_page`)."""
GATE = sessionread.gate_of("r.id", "LATERAL (SELECT ''::text AS head_sha, NULL::timestamptz AS read_at) c ON true")
READ = sessionread.Read(GATE, TYPES)
_REASON = (
    "EXISTS (SELECT 1 FROM hub.gh_sync_reason m WHERE m.kind = 'pull' AND m.object_id = g.id AND m.owner = g.owner"
    " AND m.closed_at IS NULL)"
)
DIFFERS = (
    "SELECT EXISTS (SELECT 1 FROM hub.core_pull c JOIN hub.gh_pull g ON g.repository_id = %(repository)s"
    " AND g.number = c.number AND g.owner = %(owner)s WHERE c.repo_id = %(repo)s AND c.state = 'open'"
    " AND ((g.state, g.draft, g.head_sha, g.base_ref) IS DISTINCT FROM ('open', c.draft, c.head_sha, c.base)"
    f" OR g.as_of > c.updated_at OR {_REASON}))"
    " OR EXISTS (SELECT 1 FROM hub.gh_pull g WHERE g.repository_id = %(repository)s AND g.owner = %(owner)s"
    " AND g.state = 'open' AND NOT EXISTS (SELECT 1 FROM hub.core_pull c WHERE c.repo_id = %(repo)s"
    " AND c.number = g.number AND c.state = 'open'))"
)
"""Whether the witnesses differ about an open pull request of the repository."""
PULLS = (
    "SELECT c.number, c.title, c.draft, c.author, c.head, c.base, c.created_at, GREATEST(c.updated_at,"
    " (SELECT max(x.as_of) FROM hub.gh_comment x WHERE x.repository_id = %(repository)s AND x.number = c.number"
    " AND x.owner = %(owner)s)) FROM (SELECT * FROM hub.core_pull p WHERE p.repo_id = %(repo)s AND p.state = 'open'"
    " AND (%(base)s::text IS NULL OR p.base = %(base)s) ORDER BY {order} LIMIT %(limit)s OFFSET %(offset)s) c"
    " ORDER BY {outer}"
)
NEWEST = PULLS.format(order="p.created_at DESC, p.number DESC", outer="c.created_at DESC, c.number DESC")
OLDEST = PULLS.format(order="p.created_at, p.number", outer="c.created_at, c.number")
"""A page and one more, which says that another page follows."""
STATEMENTS = (GATE, DIFFERS, NEWEST, OLDEST)
"""`tests/platform/hub/contexts/test_mirror_session_list_timing.py` times each."""


@dataclass(frozen=True)
class Page:
    """What the device asks for, as GitHub's list takes it."""

    base: str | None = None
    ascending: bool = False
    page: int = 1
    per_page: int = 30


def answer(
    connection: sessionread.Connection, asked: sessionread.Asked, page: Page, asking: sessionread.Asking
) -> dict[str, Any]:
    """The page of open pull requests (module docstring)."""
    row = sessionread.allowed(connection, READ, asked, asking, {})
    if isinstance(row, sessionread.Waiting | str):
        return sessionread.refused(row)
    position = int(row[sessionread.FACTS - 1])
    named = {"repository": row[2], "owner": asked.owner, "repo": row[sessionread.FACTS]}
    differs = connection.execute(DIFFERS, named).fetchone()
    if differs is None or differs[0]:
        return sessionread.refused(sessionread.Waiting(position))
    bounds = {"base": page.base, "limit": page.per_page + 1, "offset": (page.page - 1) * page.per_page}
    found = connection.execute(OLDEST if page.ascending else NEWEST, {**named, **bounds}).fetchall()
    more = len(found) > page.per_page
    if more and page.page == PAGE_MAX:
        return sessionread.refused("incomplete")
    return {
        "kept": True,
        "next_page": page.page + 1 if more else None,
        "pulls": [
            {
                "number": number,
                "title": title,
                "draft": draft,
                "author": author,
                "head": head,
                "base": base,
                "created_at": format_time(created),
                "updated_at": format_time(updated),
            }
            for number, title, draft, author, head, base, created, updated in found[: page.per_page]
        ],
    }
