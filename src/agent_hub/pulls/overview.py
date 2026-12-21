"""The open pull request overview of an organization (ADR-1516): its setting and the counts of its page.

- `hub.core_pull_overview` holds at most one row per organization: the ordered list of its repositories. There is no
  default and no list in the code: without a row the setting is empty and the page shows no repository.
- `answer(connection, org)`: `{repos, set_at}` of `GET /v1/orgs/{org}/pull-overview` (a member of the organization).
- `put(connection, org, user, repos, now=...)`: `PUT /v1/orgs/{org}/pull-overview` (an admin of the organization): the
  list is checked (`check`: `owner/name`, each once in any case, at most `MAX_REPOS`); an unchanged list writes
  nothing; a change writes the row (the trigger keeps the old one in `hub.row_history`, E-66) and the audit row
  `org.pull_overview` with the number of entries before and after (flat metadata; the old list itself is the kept
  row of `hub.row_history`), in the chain at once while the global audit lock is free, else committed to wait for its
  place (`agent_hub.audit.readwait.record`, ADR-1191 V51). The caller sends the frame `pulls` after the commit; the
  job `pulls.sync_overview` writes the reader's list within a second (`agent_hub.pulls.sync.sync_overview`), so the
  save waits neither for the audit lock nor for the lock of that list.
- `counts(connection, org)`: `GET /v1/orgs/{org}/pulls/open-counts` (a member of the organization), one statement:
  per repository of the setting, in its order, the number of pull requests GitHub lists as open, from the reader's
  rows of that organization (`hub.core_pull` with `state` `open`: drafts, every author, every base, with or without a
  task, also the ones a person ignores). The count is null - "not available", never a false zero - while the
  organization has no listed row of that repository, the row was never read, its newest read failed (`read_error`,
  or `read_failure`, which a failed reconciliation records and the next successful read clears), no reconciliation of
  it ever completed (`reconciled_at`, ADR-1490) or its newest read is older than `STALE_SECONDS`.
  The reader clears `read_error` with the repository's facts right after the first page, before the open pull
  requests that page queued are read and written; so a repository read for the first time, or again after a read
  error it never got past (a private repository the reader could not read, `forbidden`), counts only once its first
  reconciliation completed - never the zero or the part of its pull requests written so far.
  The same answer holds the two figures of the page's summary (calm page C14, owner decision of 2026-12-18 on release
  #1560): `total`, the sum of the counts that are not null (null while no repository has one, never a false zero), and
  `uncounted`, the number of repositories whose count is null. The page computes neither (E-58).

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

from agent_hub.audit import readwait
from agent_hub.audit.chain import AuditRow
from agent_hub.audit.recorder import deferred, unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError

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
    " OR r.read_failure IS NOT NULL OR r.reconciled_at IS NULL"
    " OR r.read_at < %(now)s - make_interval(secs => %(stale)s) THEN NULL"
    " ELSE (SELECT count(*) FROM hub.core_pull p WHERE p.repo_id = r.id AND p.state = 'open') END"
    " FROM hub.core_pull_overview o CROSS JOIN LATERAL unnest(o.repos) WITH ORDINALITY AS s(name, position)"
    " LEFT JOIN hub.core_repo r ON r.org_id = o.org_id AND r.unlisted_at IS NULL AND r.full_name = lower(s.name)"
    " WHERE o.org_id = %(org)s ORDER BY s.position"
)
"""The counts of the page (module docstring): the setting's names in order, each with the open pull requests of the
organization's listed row of that name (the unique index `core_repo_listed_name`, the partial index of the open pull
requests of a repository)."""


_LOCKED: LiteralString = "SELECT repos FROM hub.core_pull_overview WHERE org_id = %s FOR UPDATE"
"""The organization's setting, locked for this save: a save of the same organization waits for this one's commit."""
_FIRST: LiteralString = (
    "INSERT INTO hub.core_pull_overview (org_id, repos, set_by, set_at) VALUES (%s, %s, %s, %s)"
    " ON CONFLICT (org_id) DO NOTHING RETURNING org_id"
)
"""The organization's first setting. While no row exists `_LOCKED` locks nothing, so two first saves of one
organization meet here: the second one's insert waits for the first one's commit and inserts nothing, and that save
then reads and locks the first one's row (`put`), so its audit row counts the entries before it and an equal list is
no change."""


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
    (module docstring); True when the list changed. It waits for no lock another transaction may hold long: the row
    lock of the organization's setting is held only by another save of it, whose transaction takes no lock that waits,
    and the audit row goes through `agent_hub.audit.readwait.record` (ADR-1191 V51)."""
    wanted = check(repos)
    row = connection.execute(_LOCKED, (org_id,)).fetchone()
    if row is None and connection.execute(_FIRST, (org_id, wanted, user, now)).fetchone() is not None:
        before: list[str] | None = None  # the organization's first setting, written by this save
    else:
        if row is None:  # another first save of the organization committed meanwhile: its row, locked now
            row = connection.execute(_LOCKED, (org_id,)).fetchone()
            assert row is not None
        before = list(row[0])
        if before == wanted:
            unchanged()
            return False
        connection.execute(
            "UPDATE hub.core_pull_overview SET repos = %s, set_by = %s, set_at = %s WHERE org_id = %s",
            (wanted, user, now, org_id),
        )
    waiting = readwait.record(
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
    if waiting is not None:
        deferred()  # the row is committed with the change and waits for its place (`readwait`)
    return True


def counts(connection: Connection, org_id: UUID, now: datetime) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/pulls/open-counts` (module docstring) at the hub's time `now`."""
    rows = connection.execute(COUNTS, {"org": org_id, "stale": STALE_SECONDS, "now": now}).fetchall()
    repos = [{"repo": name, "open": None if count is None else int(count)} for name, count in rows]
    counted = [repo["open"] for repo in repos if repo["open"] is not None]
    return {"repos": repos, "total": sum(counted) if counted else None, "uncounted": len(repos) - len(counted)}
