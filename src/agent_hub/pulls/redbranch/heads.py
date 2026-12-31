"""The heads of a listed branch and the way from each to the one before it (`hub.core_branch_head`, ADR-4679)."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID


def pushed(connection: Any, repo: UUID, branch: str, head: str, *, before: str | None, now: datetime) -> None:
    """Keep the head a delivered push gave a listed branch, with the one before it; `before` is None for a push that is
    no plain one, after which nobody knows what lies between. A row the judge wrote first learns it later."""
    connection.execute(
        "INSERT INTO hub.core_branch_head AS h (branch_id, org_id, head_sha, before_sha, seen_at)"
        " SELECT b.id, b.org_id, %s, %s, %s FROM hub.core_branch b WHERE b.repo_id = %s AND b.name = %s"
        " AND b.unlisted_at IS NULL ON CONFLICT (branch_id, head_sha) DO UPDATE SET before_sha = EXCLUDED.before_sha"
        " WHERE h.before_sha IS NULL AND EXCLUDED.before_sha IS NOT NULL",
        (head, before, now, repo, branch),
    )
