"""The open pull request overview of an organization (ADR-1516): its setting and the counts of its page.

- `hub.core_pull_overview` holds at most one row per organization: the ordered list of its repositories. There is no
  default and no list in the code: without a row the setting is empty and the page shows no repository.
- `answer(connection, org)`: `{repos, set_at}` of `GET /v1/orgs/{org}/pull-overview` (a member of the organization).
- `put(connection, org, user, repos, now=...)`: `PUT /v1/orgs/{org}/pull-overview` (an admin of the organization): the
  list is checked (`check`: `owner/name`, each once in any case, at most `MAX_REPOS`); an unchanged list writes
  nothing; a change writes the row (the trigger keeps the old one in `hub.row_history`, E-66) and the audit row
  `org.pull_overview` with the number of entries before and after (flat metadata; the old list itself is the kept
  row of `hub.row_history`). The caller then writes the reader's list
  (`agent_hub.pulls.sync.sync_in`) in the same transaction and, after the commit, sends the frame `pulls`.
- `counts(connection, org)`: `GET /v1/orgs/{org}/pulls/open-counts` (a member of the organization), one statement:
  per repository of the setting, in its order, the number of pull requests GitHub lists as open, from the reader's
  rows of that organization (`hub.core_pull` with `state` `open`: drafts, every author, every base, with or without a
  task, also the ones a person ignores). The count is null - "not available", never a false zero - while the
  organization has no listed row of that repository, the row was never read, its newest read failed (`read_error`,
  or `read_failure`, which a failed reconciliation records and the next successful read clears) or its newest read is
  older than `STALE_SECONDS`.
  The same answer holds the two figures of the page's summary (calm page C14, owner decision of 2026-12-18 on release
  #1560): `total`, the sum of the counts that are not null (null while no repository has one, never a false zero), and
  `uncounted`, the number of repositories whose count is null. The page computes neither (E-58).

- `open_list(connection, org, user, name, after, now)`: `GET /v1/orgs/{org}/pulls/open-list` (a member of the
  organization, owner decision of 2026-12-19 on the one entry "Pull Requests"), one statement: the open pull requests
  of one repository of the setting, exactly the rows its count of `counts` counts (the same rows, the same condition of
  a current read), newest number first, at most `OPEN_LIST_MAX` per page; `after` is the number of the last row of the
  page before. The repository must be an entry of the setting (any case), else `404 not_found`: the read is scoped to
  the setting and never names a repository of the organization the setting does not name. Each row holds GitHub's facts
  only - number, title, author, draft, base, release, created and updated time - and whether the caller ignores it; no
  task, workgroup or review, so the read widens neither the access to a workgroup nor to coordination. While its count
  is null the read answers `open` null and no row, never a row that looks current and is not.

Only the organization's own rows count, so a setting of another organization that names the same repository reads
nothing of the core organization (ADR-1516 section 3).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AUDIT_LOCK, AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.pulls.ignores import IGNORED

Connection = psycopg.Connection[Any]
AUDIT = "org.pull_overview"
MAX_REPOS = 50
REPO_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}")
"""`owner/name` as GitHub allows them (the pattern of `agent_hub.pulls.core_repos.REPO_RE`)."""
STALE_SECONDS = 600
"""A read older than this is no current count: twice the reconciliation interval while the bucket runs low (300 s,
ADR-1137 section 3), so a reader that reads keeps every count, and one that stopped shows a dash within ten minutes."""

COUNTS: LiteralString = (
    "SELECT s.name, CASE WHEN r.id IS NULL OR r.read_at IS NULL OR r.read_error IS NOT NULL"
    " OR r.read_failure IS NOT NULL OR r.read_at < %(now)s - make_interval(secs => %(stale)s) THEN NULL"
    " ELSE (SELECT count(*) FROM hub.core_pull p WHERE p.repo_id = r.id AND p.state = 'open') END"
    " FROM hub.core_pull_overview o CROSS JOIN LATERAL unnest(o.repos) WITH ORDINALITY AS s(name, position)"
    " LEFT JOIN hub.core_repo r ON r.org_id = o.org_id AND r.unlisted_at IS NULL AND r.full_name = lower(s.name)"
    " WHERE o.org_id = %(org)s ORDER BY s.position"
)
"""The counts of the page (module docstring): the setting's names in order, each with the open pull requests of the
organization's listed row of that name (the unique index `core_repo_listed_name`, the partial index of the open pull
requests of a repository)."""

OPEN_LIST_MAX = 50
"""The rows of one page of `open_list`."""
AFTER_NONE = 2**31
"""`after` of the first page: above every number a pull request can have (`agent_hub.pulls.routes.NUMBER_MAX`)."""

OPEN_LIST: LiteralString = (
    "SELECT s.name, c.current,"
    " CASE WHEN c.current THEN (SELECT count(*) FROM hub.core_pull p WHERE p.repo_id = r.id AND p.state = 'open') END,"
    " CASE WHEN c.current THEN (SELECT coalesce(jsonb_agg(jsonb_build_object('number', x.number, 'title', x.title,"
    " 'author', x.author, 'draft', x.draft, 'base', x.base, 'release', x.release, 'created_at', x.created_at,"
    " 'updated_at', x.updated_at, 'ignored', x.ignored) ORDER BY x.number DESC), '[]'::jsonb)"
    " FROM (SELECT p.number, p.title, p.author, p.draft, p.base, p.release, p.created_at, p.updated_at, "
    + IGNORED
    + " AS ignored FROM hub.core_pull p WHERE p.repo_id = r.id AND p.state = 'open' AND p.number < %(after)s"
    " ORDER BY p.number DESC LIMIT %(limit)s) x) END"
    " FROM hub.core_pull_overview o CROSS JOIN LATERAL unnest(o.repos) AS s(name)"
    " LEFT JOIN hub.core_repo r ON r.org_id = o.org_id AND r.unlisted_at IS NULL AND r.full_name = lower(s.name)"
    " CROSS JOIN LATERAL (SELECT r.id IS NOT NULL AND r.read_at IS NOT NULL AND r.read_error IS NULL"
    " AND r.read_failure IS NULL AND r.read_at >= %(now)s - make_interval(secs => %(stale)s) AS current) c"
    " WHERE o.org_id = %(org)s AND lower(s.name) = %(name)s"
)
"""One repository of the setting (module docstring): its name as the setting holds it, whether its count is current
(the negation of the condition of `COUNTS` that makes a count null), the count, and one page of its open pull
requests by the unique index `(repo_id, number)` or the partial index of the open ones."""


def setting(connection: Connection, org_id: UUID | str) -> list[str]:
    """The repositories of the organization's setting in its order; empty without a row."""
    row = connection.execute("SELECT repos FROM hub.core_pull_overview WHERE org_id = %s", (org_id,)).fetchone()
    return [] if row is None else list(row[0])


def answer(connection: Connection, org_id: UUID) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/pull-overview` (module docstring)."""
    row = connection.execute("SELECT repos, set_at FROM hub.core_pull_overview WHERE org_id = %s", (org_id,)).fetchone()
    return {"repos": [] if row is None else list(row[0]), "set_at": None if row is None else format_time(row[1])}


def check(repos: Sequence[str]) -> list[str]:
    """The list as it is stored, or `400 params_invalid` with the pointer of every entry that is no `owner/name` or
    names a repository an earlier entry names (any case), and of the list when it is too long."""
    if len(repos) > MAX_REPOS:
        raise HubError("params_invalid", detail={"pointers": ["/repos"]})
    wrong: list[str] = []
    seen: set[str] = set()
    for index, name in enumerate(repos):
        if REPO_RE.fullmatch(name) is None or name.lower() in seen:
            wrong.append(f"/repos/{index}")
        seen.add(name.lower())
    if wrong:
        raise HubError("params_invalid", detail={"pointers": wrong})
    return list(repos)


def put(connection: Connection, org_id: UUID, user: UUID, repos: Sequence[str], *, now: datetime) -> bool:
    """`PUT /v1/orgs/{org}/pull-overview` in the caller's transaction, after the caller checked the admin right
    (module docstring); True when the list changed."""
    wanted = check(repos)
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))  # the audit lock before the row
    row = connection.execute(
        "SELECT repos FROM hub.core_pull_overview WHERE org_id = %s FOR UPDATE", (org_id,)
    ).fetchone()
    before = None if row is None else list(row[0])
    if before == wanted:
        unchanged()
        return False
    connection.execute(
        "INSERT INTO hub.core_pull_overview (org_id, repos, set_by, set_at) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (org_id) DO UPDATE SET repos = EXCLUDED.repos, set_by = EXCLUDED.set_by,"
        " set_at = EXCLUDED.set_at",
        (org_id, wanted, user, now),
    )
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=AUDIT,
            result="ok",
            org_id=org_id,
            target_kind="org",
            target_id=str(org_id),
            detail={"before_count": len(before or []), "count": len(wanted)},
        ),
    )
    return True


def counts(connection: Connection, org_id: UUID, now: datetime) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/pulls/open-counts` (module docstring) at the hub's time `now`."""
    rows = connection.execute(COUNTS, {"org": org_id, "stale": STALE_SECONDS, "now": now}).fetchall()
    repos = [{"repo": name, "open": None if count is None else int(count)} for name, count in rows]
    counted = [repo["open"] for repo in repos if repo["open"] is not None]
    return {"repos": repos, "total": sum(counted) if counted else None, "uncounted": len(repos) - len(counted)}


def _json_time(value: str | None) -> str | None:
    """A time as `jsonb_build_object` writes a `timestamptz`, in the format of the API."""
    return None if value is None else format_time(datetime.fromisoformat(value))


def open_list(
    connection: Connection, org_id: UUID, user: UUID, name: str, *, after: int | None, now: datetime
) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/pulls/open-list` (module docstring) for the repository `name` (`owner/name`
    in lower case) at the hub's time `now`; `not_found` when the setting does not name it."""
    row = connection.execute(
        OPEN_LIST,
        {
            "org": org_id,
            "user": user,
            "name": name,
            "after": AFTER_NONE if after is None else after,
            "limit": OPEN_LIST_MAX + 1,
            "stale": STALE_SECONDS,
            "now": now,
        },
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    repo, current, count, items = row
    if not current:
        return {"repo": repo, "open": None, "pulls": [], "more": False, "next": None}
    page = [
        {
            **item,
            "number": int(item["number"]),
            "created_at": _json_time(item["created_at"]),
            "updated_at": _json_time(item["updated_at"]),
        }
        for item in items[:OPEN_LIST_MAX]
    ]
    more = len(items) > OPEN_LIST_MAX
    return {
        "repo": repo,
        "open": int(count),
        "pulls": page,
        "more": more,
        "next": page[-1]["number"] if more else None,
    }
