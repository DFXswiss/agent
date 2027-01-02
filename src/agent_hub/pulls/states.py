"""The stored state of every open pull request the hub reads for an organization: `GET /v1/orgs/{org}/pulls/states`, the
read of a program that follows pull requests (`agent-platform pr list`), beside the page's own reads (ADR-1516).

It answers rows as the reader stored them and works out nothing: those of the listed core repositories and those of the
other repositories of the GitHub owners with an active webhook into the hub (`agent_hub.pulls.covered`), in the order
of the repository's ID and the number. A repository that is archived or closed to the hub's App has no row here,
since nobody keeps its rows current, and one the hub never read completely has none yet, since its rows would look
like all of them. An ended pull request has none either, though the hub keeps its row: the links that
name one without an outcome only grow in number, so a read of them had no bound (ADR-1191).

An open pull request the platform created has a row here in every repository, whatever the hub can read of it (ADR-4675,
`agent_hub.pulls.covered.created`), and every member finds its repository in `repos` with the reason: the page shows
that pull request to each of them already. An archived repository has the reader `failing`, and one of an organization
whose own installation this hub has no reader for has the reader `not_configured` and no read error, unlike one no
installation reaches (`read_error` `not_installed`).

The hub alone decides whether the `open` of such a row is a fact, by the rule of its counts (`_KNOWN`). Where it is none
- GitHub never answered for the pull request, or the hub cannot read its repository, for whatever reason - the row says
that GitHub's answer is missing, in the one form for that: `read_at` null, `base` and `head` `unknown`, no merge state.
A client shows a `display_only` row of this form as unknown and judges nothing itself.

A repository stands here once: from the moment it is a listed core repository its rows are the core ones, also while
the job `pulls.covered_repos` has not retired its covered row yet (`agent_hub.pulls.covered.repos.UNLISTED`).

- `pulls`: at most `STATES_MAX` per page; `after` is the ID of the last pull request of the page before, which may have
  ended meanwhile: its place stays. The review of a core repository is the one its pages show (`review_source.SHOWN`).
- `display_only`: the pull request is of no core repository (`hub.core_repo.coordinated`), so the platform shows it and
  starts nothing on it.
- `task`: the responsible task, for a caller who reads its workgroup; `task_hidden` says that there is another one.
- `repos`, on the first page alone: each repository with the state of its read, so the caller knows how old the rows are
  and that a repository without one was read. The reader of a covered repository is `failing` while its newest read
  failed for another reason than GitHub's rate limit: the rows are those of the read before. One the App cannot reach
  is named to an admin only (ADR-3765).
- `unreadable_total`, `unreadable`, `pending_total` and `pending`, on the first page alone: what `open-counts` says of
  the repositories outside its totals (`agent_hub.pulls.shown.outside`), the names to an admin only. The request reads
  them as the job `pulls.covered_repos` stored them in its newest pass, and counts and lists no repository for them.

`GET .../pulls/summary` stays the list of the core repositories: its readers take it as that.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub.errors import HubError
from agent_hub.pulls import overview, review_source, shown
from agent_hub.pulls.covered import created
from agent_hub.pulls.covered.repos import UNLISTED

Connection = psycopg.Connection[Any]
STATES_MAX = 100
"""The pull requests of one page."""
HELD = ("throttled", "rate_limited")
"""The failures of a read that GitHub's rate limit held up (`agent_hub.pulls.reader.HOLDING`)."""

_SHOWN = review_source.SHOWN
_FIELDS: LiteralString = (
    "p.id, p.repo_id, p.number, r.full_name, p.title, p.author, p.draft, p.base, p.head, p.head_sha, p.mergeable,"
    " p.mergeable_current, p.ci, p.read_at, p.responsible_task"
)
_ROWS: LiteralString = (
    " p WHERE p.org_id = %(org)s AND p.state = 'open' AND (p.repo_id, p.number) > (%(repo)s, %(number)s)"
)
_PAGE: LiteralString = " ORDER BY p.repo_id, p.number LIMIT %(limit)s) p"
_COLUMNS: LiteralString = (
    "s.id, s.repo_id, s.number, s.full_name, s.title, s.author, s.draft, s.base, s.head, s.head_sha, s.mergeable,"
    " s.mergeable_current, s.ci, s.read_at, s.responsible_task, s.display_only, s.result1, s.on_head1, s.result2,"
    " s.on_head2, s.known"
)
"""The columns of the answer in the order `_row` takes them; `known` says whether the stored `open` is a fact."""
_KNOWN: LiteralString = "(r.state = 'covered' AND " + created.ANSWERED_PULL + ")"
"""`created.ANSWERED_PULL` and `created.READABLE_REPO`, here of the repository `r`: the rule by which the counts take a
pull request or leave it out (`shown.store`, `shown.settle`)."""
STATES: LiteralString = (
    "SELECT "
    + _COLUMNS
    + ", t.number, t.wg_id FROM ((SELECT "
    + _FIELDS
    + ", NOT r.coordinated AS display_only, "
    + _SHOWN["review1_result"]
    + " AS result1, "
    + _SHOWN["review1_on_head"]
    + " AS on_head1, "
    + _SHOWN["review2_result"]
    + " AS result2, "
    + _SHOWN["review2_on_head"]
    + " AS on_head2, true AS known FROM (SELECT p.* FROM hub.core_pull"
    + _ROWS
    + " AND EXISTS (SELECT 1 FROM hub.core_repo l WHERE l.id = p.repo_id AND l.unlisted_at IS NULL"
    " AND l.full_name IS NOT NULL)"
    + _PAGE
    + " JOIN hub.core_repo r ON r.id = p.repo_id"
    + review_source.join()
    + ") UNION ALL (SELECT "
    + _FIELDS
    + ", true, p.review1_result, p.review1_on_head, p.review2_result, p.review2_on_head, "
    + _KNOWN
    + " FROM (SELECT p.* FROM hub.covered_pull"
    + _ROWS
    + " AND EXISTS (SELECT 1 FROM hub.covered_repo c WHERE c.id = p.repo_id AND ((c.state = 'covered'"
    " AND c.reconciled_at IS NOT NULL AND NOT c.only_created) OR (p.platform AND c.state <> 'retired')) AND "
    + UNLISTED
    + ")"
    + _PAGE
    + " JOIN hub.covered_repo r ON r.id = p.repo_id)) s LEFT JOIN hub.task t ON t.id = s.responsible_task"
    " ORDER BY s.repo_id, s.number LIMIT %(limit)s"
)
"""The first open pull requests of each table after a place, by the partial index of its open ones on repository and
number, and of these the first ones of both."""
PLACE: LiteralString = " UNION ALL ".join(
    "SELECT p.repo_id, p.number FROM " + source.pull + " p WHERE p.id = %(after)s AND p.org_id = %(org)s"
    for source in shown.SOURCES
)
REPOS: LiteralString = (
    "SELECT r.full_name, NOT r.coordinated, r.reader, r.read_error, r.read_at FROM hub.core_repo r"
    " WHERE r.org_id = %(org)s AND r.unlisted_at IS NULL AND r.full_name IS NOT NULL UNION ALL"
    " SELECT c.full_name, true,"
    " CASE WHEN c.state = 'archived' THEN 'failing' WHEN c.read_failure IS NULL THEN 'ok'"
    " WHEN c.read_failure = ANY(%(held)s) THEN 'throttled' WHEN c.read_failure = 'not_configured'"
    " THEN 'not_configured' ELSE 'failing' END, CASE WHEN c.state NOT IN ('covered', 'archived')"
    " AND c.read_failure IS DISTINCT FROM 'not_configured' THEN c.state END, c.read_at FROM hub.covered_repo c"
    " WHERE c.org_id = %(org)s AND ((c.state = ANY(%(states)s) AND (c.state <> 'covered' OR"
    " (c.reconciled_at IS NOT NULL AND NOT c.only_created))) OR (c.state <> 'retired' AND EXISTS (SELECT 1"
    " FROM hub.covered_pull p WHERE p.org_id = c.org_id AND p.repo_id = c.id AND p.platform AND p.state = 'open')))"
    " AND " + UNLISTED + " ORDER BY 2, full_name LIMIT %(limit)s"
)
"""The first `REPOS_MAX` repositories of an organization with whether they are display-only and the state of their
read, the coordinated core repositories first and each kind by name; a covered one that lost its App has that as its
read error. A listed core repository the hub reads only for the overview (`coordinated` false) is one of them, as its
rows are in `STATES`."""
REPOS_MAX = 500
"""The repositories `repos` names at most: `maxItems` of `repos` in the contract of the route."""


def _review(result: str | None, on_head: bool) -> dict[str, Any]:
    return {"result": result, "on_head": on_head}


def _row(row: Sequence[Any], wgs: frozenset[UUID]) -> dict[str, Any]:
    """One row of the answer from the stored values; one the hub does not know to be open as GitHub's answer is missing
    (module docstring)."""
    ident, _repo, number, name, title, author, draft, base, head, head_sha, mergeable, current, ci, read_at, *rest = row
    task, display_only, result1, on_head1, result2, on_head2, known, task_number, wg = rest
    visible = task is not None and wg in wgs
    if not known:
        base = head = created.UNREAD
        mergeable, current, read_at = None, False, None
    return {
        "id": str(ident),
        "repo": name,
        "number": number,
        "title": title,
        "author": author,
        "state": "open",
        "draft": draft,
        "base": base,
        "head": head,
        "head_sha": head_sha,
        "mergeable": mergeable,
        "mergeable_current": current,
        "ci": ci,
        "review1": _review(result1, on_head1),
        "review2": _review(result2, on_head2),
        "read_at": overview.time_of(read_at),
        "task": {"id": str(task), "number": task_number} if visible else None,
        "task_hidden": task is not None and not visible,
        "display_only": display_only,
    }


def _repos(connection: Connection, org_id: UUID, names: bool) -> list[dict[str, Any]]:
    """The repositories of the first page by name, at most `REPOS_MAX` (`REPOS`: beyond that the coordinated core
    repositories stay and the last covered ones by name are left out); with `names` also those the App cannot reach."""
    states = ["covered", *(["not_installed", "forbidden"] if names else [])]
    asked = {"org": org_id, "held": list(HELD), "states": states, "limit": REPOS_MAX}
    rows = connection.execute(REPOS, asked).fetchall()
    return [
        {
            "repo": name,
            "display_only": display_only,
            "reader": reader,
            "read_error": error,
            "read_at": overview.time_of(read_at),
        }
        for name, display_only, reader, error, read_at in sorted(rows, key=lambda row: str(row[0]))
    ]


def states(
    connection: Connection, org_id: UUID, user: UUID, *, after: UUID | None, records: bool, names: bool
) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/pulls/states` (module docstring) for the caller `user`; `400 request_invalid`
    for an `after` that is no pull request of the organization. `records` is the switch `records_decide`
    (`review_source.params`) and `names` whether the caller is an admin of the organization."""
    place: Sequence[Any] = (UUID(int=0), 0)
    if after is not None:
        found = connection.execute(PLACE, {"after": after, "org": org_id}).fetchone()
        if found is None:
            raise HubError("request_invalid", detail={"pointers": ["/after"]})
        place = found
    wgs = frozenset(overview.readable(connection, org_id, user))
    connection.execute(overview.NO_JIT)
    asked = {"org": org_id, "repo": place[0], "number": place[1], "limit": STATES_MAX + 1}
    rows = connection.execute(STATES, {**asked, **review_source.params(records)}, prepare=False).fetchall()
    page = [_row(row, wgs) for row in rows[:STATES_MAX]]
    more = len(rows) > STATES_MAX
    left = shown.outside(connection, org_id, names) if after is None else dict.fromkeys(shown.OUTSIDE)
    return {
        "pulls": page,
        "repos": _repos(connection, org_id, names) if after is None else [],
        **left,
        "next": page[-1]["id"] if more else None,
        "more": more,
    }
