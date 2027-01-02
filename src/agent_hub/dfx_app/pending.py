"""Which refresh of the pull request of a measuring run is still open (ADR-1759 section 4, ADR-2852 point 15): the hub's
own record that decides whether a client of `measuring.results` may finish what an earlier one began.

A client that finishes a refresh reads nothing at GitHub (E-93), so it cannot know the commit and the pull request from
there. It never takes them from its caller either: `provider.ScopedClient` asks `pending_of` for exactly this
organization, repository, commit and number, when a recovery begins and again right before each send of its two writes,
once the token is there, also before a write GitHub answered with `401` is repeated. It refuses every pair the hub did
not record. The record is one only while

- the run is done, ended less than `SERVES` ago (`SERVING`), and its commit still waits for its text, or the time has
  come to send that text once more (`OPEN`, `measuring.store.told`),
- its pull request, as the central synchronizer read it last, is open, goes from `BRANCH` into `BASE` and has the commit
  or the one before it as its head (`OWN`), so one somebody pointed at another branch is none, and
- no newer run was written into the same pull request (`NEWEST`).

The job `measuring.publish` looks for its refreshes with the same conditions, so the two cannot drift apart.

A commit gets into the record only through `provider.ScopedClient.record`, which takes none but a commit the same client
made of the two lists and GitHub verified.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.dfx_app.results import BASE, BRANCH

Pending = Callable[[str, str, str, int], bool]
"""Whether the organization's repository has this commit and this pull request waiting."""
SERVES = timedelta(hours=72)
"""How long the results of a run serve a release: an older pull request gets neither a new commit nor a text."""
SERVING = "m.ended_at > %s"
"""The run ended after the time given, which is `SERVES` ago."""
OPEN = "(m.text_sha = m.commit_sha AND (m.text_base IS NOT NULL OR m.text_again_at <= %s))"
"""The text of the run's commit is to be sent at the time given: at once while GitHub did not take it (`text_base`), and
once more when its time has come. A time beside `text_base` is a stale one of an earlier commit and holds nothing back:
the hub of an earlier version, back after a rollback, keeps a newer commit and leaves that time as it was."""
OWN = (
    f"(p.state = 'open' AND p.base = '{BASE}' AND p.head = '{BRANCH}' AND p.head_sha IN (m.commit_sha, m.follows_sha))"
)
NEWEST = (
    "NOT EXISTS (SELECT 1 FROM hub.measuring_run n WHERE n.repo_id = m.repo_id AND n.number = m.number"
    " AND n.state = 'done' AND (n.created_at, n.id) > (m.created_at, m.id))"
)
PENDING = (
    "SELECT 1 FROM hub.measuring_run m JOIN hub.core_repo r ON r.id = m.repo_id"
    " JOIN hub.core_pull p ON p.repo_id = m.repo_id AND p.number = m.number"
    " WHERE m.org_id = %s AND r.org_id = m.org_id AND lower(r.full_name) = lower(%s) AND m.commit_sha = %s"
    f" AND m.number = %s AND m.state = 'done' AND {SERVING} AND {OWN} AND {OPEN} AND {NEWEST} LIMIT 1"
)


def _now() -> datetime:
    return datetime.now(UTC)


def pending_of(pool: Any, *, clock: Callable[[], datetime] = _now) -> Pending:
    """The record of `pool`'s database (module docstring), read in the hub's job `measuring.publish` only, never in an
    Agent API request (ADR-1191)."""

    def pending(org_id: str, repo: str, commit: str, number: int) -> bool:
        with transaction(pool) as connection:
            now = clock()
            asked = (org_id, repo, commit, number, now - SERVES, now)
            return connection.execute(PENDING, asked).fetchone() is not None

    return pending
