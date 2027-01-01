"""The moves of a core repository's branches as numbers that only go up (`hub.core_base_move`, ADR-3826, fourth
amendment, point 1).

GitHub's answer of a read may have been computed for the tip a base had when the read began. The head of a branch does
not tell whether it moved since: it may have moved away and back. So every move gets a number, larger than every one
before it in the repository, whether the hub lists the branch or not, and whether it lists the repository or not:

- `move`: a delivered push to the branch (`handoff._push`, `handoff._move_unlisted`), or a head the reconciliation found
  elsewhere (`store.write_branch`), under the lock of the repository's heads (`locks.lock_heads`), held until the commit:
  so the numbers become visible in their order. To list or unlist a branch or its repository is no move: the branch
  stands where it stood, and a push meanwhile has its own number;
- `newest`: the largest number, noted before the first request of a read or a reconciliation;
- `since`: which branches moved after it, read under the same lock before the answer is written. A push whose
  transaction had not committed when `newest` read gets a larger number, so it counts as a move: a read too many, never
  a stale merge state.

A hub of the version before the numbers gives none. While it runs beside this one (a rolling start), what it writes is
missed here, and the first reconciliation that began after its last write puts it right (ADR-695)."""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from typing import Any
from uuid import UUID

MOVE = (
    "INSERT INTO hub.core_base_move (repo_id, name, org_id, moved, moved_at)"
    " SELECT %(repo)s, %(name)s, %(org)s, COALESCE(max(k.moved), 0) + 1, %(now)s FROM hub.core_base_move k"
    " WHERE k.repo_id = %(repo)s"
    " ON CONFLICT (repo_id, name) DO UPDATE SET moved = EXCLUDED.moved, moved_at = EXCLUDED.moved_at"
)
"""The largest number is the end of the index `core_base_move_newest`."""


def move(connection: Any, repo_id: UUID, org_id: UUID, name: str, now: datetime) -> None:
    """The branch `name` moved; the caller holds the lock of the repository's heads."""
    connection.execute(MOVE, {"repo": repo_id, "org": org_id, "name": name, "now": now})


def newest(connection: Any, repo_id: UUID) -> int:
    """The number of the repository's newest move (0: none)."""
    row = connection.execute(
        "SELECT COALESCE(max(moved), 0) FROM hub.core_base_move WHERE repo_id = %s", (repo_id,)
    ).fetchone()
    return int(row[0])


def since(connection: Any, repo_id: UUID, names: Collection[str], mark: int) -> frozenset[str]:
    """Which of the branches `names` moved after the number `mark`; the caller holds the lock of the repository's
    heads."""
    rows = connection.execute(
        "SELECT name FROM hub.core_base_move WHERE repo_id = %s AND name = ANY(%s) AND moved > %s",
        (repo_id, list(names), mark),
    ).fetchall()
    return frozenset(row[0] for row in rows)
