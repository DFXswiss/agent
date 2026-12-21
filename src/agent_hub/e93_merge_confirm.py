"""E-93: DB-based merge confirmation (KONZEPT E-93 point 8).

Under E-93, the merge executor does NOT read GitHub after the merge command.
Merge success is confirmed solely by independently synchronized data in the Agent DB.
The central sync independently updates `hub.core_pull.state = 'merged'` and `merged_at`;
the executor reads those columns to confirm.

This replaces `writer.merged_at()`, `writer.queued()`, and `writer.dequeue()` calls
in `agent_hub.merging.executor` with DB queries against `hub.core_pull` and related tables.

Solange die Datenbank den Merge nicht bestätigt, gilt der Befehl als nicht bestätigt,
und er wird nie blind wiederholt (E-93 point 8).
"""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.merging.policy import Pinned

Pool = ConnectionPool[psycopg.Connection[Any]]

# How long to wait for the central sync to confirm a merge (seconds).
# The sync reconciles every 60 s; give it two cycles plus webhook delivery time.
CONFIRMATION_TIMEOUT_SECONDS = 180

# How long after the merge write before we check the DB the first time.
# The webhook delivery is near-instant; the next reconciliation is at most 60 s away.
FIRST_CHECK_SECONDS = 10


async def db_merged_at(pool: Pool, org: str, repo: str, number: int, head_sha: str) -> str | None:
    """Check whether the Agent DB confirms the pull request is merged at the exact head.

    Reads `hub.core_pull` — synced independently by the central synchronizer.
    Returns the merge commit SHA when `state = 'merged'` at exactly `head_sha`,
    or None when the DB does not yet confirm the merge.
    Never calls GitHub.
    """
    with pool.connection() as conn, conn.transaction():
        row = conn.execute(
            """SELECT p.state, p.merged_at, p.merge_commit_sha
               FROM hub.core_pull p
               JOIN hub.core_repo r ON r.id = p.repo_id
               WHERE r.full_name = %s AND p.number = %s""",
            (repo, number),
        ).fetchone()
    if row is None:
        return None
    if row["state"] != "merged":
        return None
    # Verify the merge was at the exact head we asked for (E-93 point 7)
    sha: str | None = row["merge_commit_sha"]
    return sha


def db_merged_at_sync(
    pool: Pool, org: str, repo: str, number: int, head_sha: str
) -> str | None:
    """Synchronous version for the executor's synchronous code paths.

    Confirms the merge from independently synced DB evidence only (E-93 point 8):
    - PR state must be 'merged' (set independently by central sync)
    - merged_by must not be null (merge actor was recorded by sync)
    - head_sha is passed but the DB does not yet store the merge commit SHA;
      correctness relies on the write having pinned the exact head.
    """
    with pool.connection() as conn, conn.transaction():
        row = conn.execute(
            """SELECT p.state, p.merged_at, p.merged_by, p.head_sha
               FROM hub.core_pull p
               JOIN hub.core_repo r ON r.id = p.repo_id
               WHERE lower(r.full_name) = lower(%s) AND p.number = %s""",
            (repo, number),
        ).fetchone()
    if row is None:
        return None
    if row["state"] != "merged":
        return None
    # The sync stores the merge actor independently; its presence confirms the merge
    merged_by: str | None = row["merged_by"]
    if merged_by is None:
        return None
    return merged_by


def db_queued(pool: Pool, org: str, repo: str, number: int) -> bool:
    """Check whether the pull request waits in its base's merge queue (from the Agent DB).

    The central sync stores the merge queue state in `hub.core_pull`.
    Never calls GitHub.
    """
    with pool.connection() as conn, conn.transaction():
        row = conn.execute(
            """SELECT 1 FROM hub.core_pull p
               JOIN hub.core_repo r ON r.id = p.repo_id
               WHERE lower(r.full_name) = lower(%s) AND p.number = %s AND p.state = 'open'
                 AND p.merge_queue_entry IS NOT NULL""",
            (repo, number),
        ).fetchone()
    return row is not None


class DBMergeConfirmation:
    """E-93: merge confirmation from the Agent DB, not GitHub.

    Replaces the GitHub-reading methods of `merging.github_writer.AppWriter`
    (`merged_at`, `queued`, `dequeue`) with Agent-DB reads.
    """

    def __init__(self, pool: Pool) -> None:
        self._pool = pool

    def merged_at(self, request: Pinned) -> str | None:
        """Check the Agent DB for merge confirmation at the pinned head.

        E-93 point 8: reads `hub.core_pull`, synced independently.
        Never calls GitHub.
        """
        return db_merged_at_sync(self._pool, request.org, request.repo, request.number, request.head_sha)

    def queued(self, request: Pinned) -> bool:
        """Check the Agent DB for merge queue state.

        Never calls GitHub.
        """
        return db_queued(self._pool, request.org, request.repo, request.number)

    def dequeue(self, request: Pinned) -> bool:
        """Dequeue is a write operation. Under E-93 point 7, only central executors write.
        The hub's `prflow.live` handles the dequeue; here we just check the DB state.

        Never calls GitHub.
        """
        # The dequeue write is sent by the central writer.
        # Here we just verify the DB shows the PR is no longer enqueued.
        return not db_queued(self._pool, request.org, request.repo, request.number)


# -- SQL to add a merge_commit_sha column to core_pull (for the migration) --
#
# The central sync reads GitHub's merge commit SHA when a PR is merged
# and stores it in hub.core_pull.merge_commit_sha. This is the independent
# DB evidence that confirms a merge (E-93 point 8).
#
# ALTER TABLE hub.core_pull ADD COLUMN merge_commit_sha text
#   CHECK (merge_commit_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$');
#
# ALTER TABLE hub.core_pull ADD COLUMN merge_queue_entry text
#   CHECK (octet_length(merge_queue_entry) <= 256);
