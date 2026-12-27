"""The pull requests of the core repositories a person ignores (ADR-1035 amendment 1, re-keyed by ADR-1137
"Coordination with open pull requests"; migration `20261214222314_core_pull_ignore`).

A row names a pull request by its row in `hub.core_pull`, which the hub keeps in the clear; the routes take it by its
repository and number. The reads of `agent_hub.pulls.read` leave the caller's active rows out of the caller's answer
(`IGNORED`): out of the list (`ignored=0`, the default; `ignored=1` lists only them), out of the counts of the summary
(each repository names how many open ones it left out, `ignored`) and out of the change feed. Only the caller's own
answer changes: nobody else sees or counts what a person ignores.

- `ignores`: the caller's active rows of pull requests of listed repositories of the organization, oldest first, at
  most `IGNORE_MAX`, each with the pull request's repository, number, title and state.
- `add`: a new row, or the active one when the caller ignores that pull request already (`changed` false);
  `not_found` for a pull request that is no pull request of a listed repository of the organization; `quota_exceeded`
  beyond `IGNORE_MAX` active rows of the person in the organization - every active row counts, also one of a
  repository no longer listed, so the list stays within the bound when that repository is listed again.
- `remove`: ends an active row of the caller (`removed_at`, E-66); None for any other.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, LiteralString, cast
from uuid import UUID

from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError

IGNORE_MAX = 500
"""Active ignored pull requests of one person in one organization at most (the bound of `GET .../pulls/ignores`)."""

IGNORED: LiteralString = (
    "EXISTS (SELECT 1 FROM hub.core_pull_ignore i WHERE i.user_id = %(user)s AND i.core_pull_id = p.id"
    " AND i.removed_at IS NULL)"
)
"""Whether the caller ignores the pull request `p` (one probe of the index `core_pull_ignore_user`)."""

NOT_IGNORED: LiteralString = (
    "NOT EXISTS (SELECT 1 FROM hub.core_pull_ignore i WHERE i.user_id = %(user)s AND i.core_pull_id = p.id"
    " AND i.removed_at IS NULL OFFSET 0)"
)
"""That the caller does not ignore `p`, always as that one probe: without `OFFSET 0` the planner may join instead and
compare every pull request with every ignored one while the statistics are missing or old (ADR-1191: 599 ms)."""

LISTED: LiteralString = (
    "SELECT i.id, p.id, r.full_name, r.alias, p.number, p.title, p.state, i.created_at"
    " FROM hub.core_pull_ignore i JOIN hub.core_pull p ON p.id = i.core_pull_id"
    " JOIN hub.core_repo r ON r.id = p.repo_id AND r.unlisted_at IS NULL AND r.coordinated"
    " WHERE i.org_id = %s AND i.user_id = %s AND i.removed_at IS NULL ORDER BY i.created_at, i.id LIMIT %s"
)
"""The rows `ignores` lists, at most `IGNORE_MAX`: those of a repository no longer listed are kept, not shown."""

ACTIVE: LiteralString = (
    "SELECT count(*) FROM hub.core_pull_ignore WHERE org_id = %s AND user_id = %s AND removed_at IS NULL"
)
"""The rows the quota counts: every active row of the person in the organization, also one of a repository no longer
listed, which shows again once the repository is listed again on the same row."""

PULL: LiteralString = (
    "SELECT p.id FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id"
    " WHERE r.org_id = %s AND r.unlisted_at IS NULL AND r.coordinated AND (r.full_name = %s OR r.alias = %s)"
    " AND p.number = %s"
)
"""The pull request a person may ignore: one of a listed core repository (a repository the hub reads only for the
overview of ADR-1516 is none)."""


@dataclass(frozen=True)
class Ignored:
    """The row of an ignored pull request and whether this call wrote or ended it."""

    id: UUID
    pull_id: UUID
    changed: bool


def ignores(connection: Any, org: UUID, user: UUID) -> list[dict[str, Any]]:
    """`GET /v1/orgs/{org}/pulls/ignores` (module docstring)."""
    rows = connection.execute(LISTED, (org, user, IGNORE_MAX)).fetchall()
    return [
        {
            "id": str(row[0]),
            "pull_id": str(row[1]),
            "repo": row[2],
            "alias": row[3],
            "number": int(row[4]),
            "title": row[5],
            "state": row[6],
            "created_at": format_time(row[7]),
        }
        for row in rows
    ]


def add(connection: Any, org: UUID, user: UUID, repo: str, number: int, *, now: datetime) -> Ignored:
    """`user` ignores pull request `number` of `repo` (`owner/name` in lower case, or an alias) (module docstring)."""
    found = connection.execute(PULL, (org, repo, repo, number)).fetchone()
    if found is None:
        raise HubError("not_found")
    pull_id = cast(UUID, found[0])
    connection.execute("SELECT pg_advisory_xact_lock(hashtext('hub.core_pull_ignore'), hashtext(%s))", (str(user),))
    current = connection.execute(
        "SELECT id FROM hub.core_pull_ignore WHERE user_id = %s AND core_pull_id = %s AND removed_at IS NULL",
        (user, pull_id),
    ).fetchone()
    if current is not None:
        unchanged()  # an idempotent repeat: the row and its audit row are there already
        return Ignored(cast(UUID, current[0]), pull_id, False)
    if int(connection.execute(ACTIVE, (org, user)).fetchone()[0]) >= IGNORE_MAX:
        raise HubError("quota_exceeded")
    ignore_id = UUID(uuid7(int(now.timestamp() * 1000)))
    connection.execute(
        "INSERT INTO hub.core_pull_ignore (id, org_id, user_id, core_pull_id, created_at) VALUES (%s, %s, %s, %s, %s)",
        (ignore_id, org, user, pull_id, now),
    )
    return Ignored(ignore_id, pull_id, True)


def remove(connection: Any, org: UUID, user: UUID, ignore_id: UUID, now: datetime) -> Ignored | None:
    """`POST /v1/orgs/{org}/pulls/ignores/{id}/remove` (module docstring)."""
    row = connection.execute(
        "UPDATE hub.core_pull_ignore SET removed_at = %s, removed_by = %s WHERE id = %s AND org_id = %s"
        " AND user_id = %s AND removed_at IS NULL RETURNING core_pull_id",
        (now, user, ignore_id, org, user),
    ).fetchone()
    return None if row is None else Ignored(ignore_id, cast(UUID, row[0]), True)
