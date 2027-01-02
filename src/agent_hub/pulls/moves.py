"""The moves of a core repository's branches as numbers that only go up (`hub.core_base_move`, ADR-3826, fourth
amendment, point 1, and fifth amendment).

GitHub's answer of a read may have been computed for the tip a base had when the read began. The head of a branch does
not tell whether it moved since: it may have moved away and back. So every move gets a number, larger than every one
before it in the repository, whether the hub lists the branch or not, and whether it lists the repository or not:

- the database numbers each delivered push to a branch: the trigger `core_branch_place_move` of the table every hub
  writes for it (`handoff.PLACE`, hub migration `20270102043552_core_branch_place_move`), before the rest of the
  hand-off and in a savepoint an error of the rest does not roll back. So a push has its number also where a hub of the
  version before took it (a rolling start) and where its hand-off failed;
- `move`: a head the reconciliation found elsewhere (`store.write_branch`) and a merge the hub completed
  (`merging.executor._base_moved`), whose push comes later;
- both under the lock of the repository's heads (`locks.lock_heads`), held until the commit: so the numbers become
  visible in their order. To list or unlist a branch or its repository is no move: the branch stands where it stood,
  and a push meanwhile has its own number;
- `newest`: the largest number, noted before the first request of a read or a reconciliation, with the heads of the
  branches the hub keeps (`Mark`);
- `since`: which branches moved after it, read under the same lock before the answer is written. A push whose
  transaction had not committed when `newest` read gets a larger number, so it counts as a move: a read too many, never
  a stale merge state.

The reconciliation of a hub of the version before writes a head it found elsewhere without a number, so a kept head that
is another one than the mark's counts as a move too. Two such finds, away and back, lie a whole period of the
reconciliation apart (60 seconds and more), longer than an answer is under way.

`outdate` says what a move means for the pull requests the hub keeps into the branch."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import datetime
from typing import Any, NamedTuple
from uuid import UUID

from psycopg.types.json import Jsonb


class Mark(NamedTuple):
    """What the hub knew of a repository's branches before a read asked GitHub: the number of the newest move (0: none)
    and the kept head of each branch with a row, listed or not."""

    number: int
    heads: Mapping[str, str | None]


MOVE = (
    "INSERT INTO hub.core_base_move (repo_id, name, org_id, moved, moved_at)"
    " SELECT %(repo)s, %(name)s::text, %(org)s, COALESCE(max(k.moved), 0) + 1, %(now)s FROM hub.core_base_move k"
    " WHERE k.repo_id = %(repo)s HAVING octet_length(%(name)s::text) <= 255"
    " ON CONFLICT (repo_id, name) DO UPDATE SET moved = EXCLUDED.moved, moved_at = EXCLUDED.moved_at"
)
"""The largest number is the end of the index `core_base_move_newest`. The trigger of a push numbers as this does; a
name over 255 bytes is the base of no kept pull request and gets none from either."""
NEWEST = (
    "SELECT (SELECT COALESCE(max(moved), 0) FROM hub.core_base_move WHERE repo_id = %(repo)s),"
    " (SELECT COALESCE(jsonb_object_agg(name, head_sha), '{}') FROM hub.core_branch WHERE repo_id = %(repo)s)"
)
"""Both in one statement, so they are of one moment."""
SINCE = (
    "SELECT name FROM hub.core_base_move WHERE repo_id = %(repo)s AND name = ANY(%(names)s) AND moved > %(number)s"
    " UNION SELECT name FROM hub.core_branch WHERE repo_id = %(repo)s AND name = ANY(%(names)s)"
    " AND head_sha IS DISTINCT FROM (%(heads)s::jsonb ->> name)"
)
OUTDATE = (
    "UPDATE hub.core_pull SET mergeable_current = false,"
    " changed_at = GREATEST(%(now)s, changed_at, read_at) + interval '1 microsecond'"
    " WHERE (repo_id, number) IN (SELECT repo_id, number FROM hub.core_pull WHERE repo_id = %(repo)s"
    " AND base = %(base)s AND state = 'open'"
    " AND (%(reached)s::integer[] IS NULL OR number = ANY(%(reached)s::integer[]))"
    " ORDER BY number FOR NO KEY UPDATE)"
    " RETURNING number"
)
"""The merge state of every open pull request into a base that moved is not current: GitHub computed it for the head
before, as the hand-off of a push says. `changed_at` moves beyond the row's newest time with it, as
`agent_hub.pulls.handoff.OUTDATED` moves it for a delivery: in the same statement, so each row is written once while a
route may wait for it (hub migration `20270101031900_core_pull_own_change` lets the trigger of the table keep the time).
The rows are found by the partial index `core_pull_open_counts` (the repository's open pull requests) and written by the
unique key, locked in the order of their numbers after the row of the branch, as that hand-off locks them. The derived
columns stay until the next read of each."""


def move(connection: Any, repo_id: UUID, org_id: UUID, name: str, now: datetime) -> None:
    """The branch `name` moved; the caller holds the lock of the repository's heads."""
    connection.execute(MOVE, {"repo": repo_id, "org": org_id, "name": name, "now": now})


def newest(connection: Any, repo_id: UUID) -> Mark:
    """What the hub knows of the repository's branches now."""
    row = connection.execute(NEWEST, {"repo": repo_id}).fetchone()
    return Mark(int(row[0]), row[1])


def since(connection: Any, repo_id: UUID, names: Collection[str], mark: Mark) -> frozenset[str]:
    """Which of the branches `names` moved after the `mark`; the caller holds the lock of the repository's heads."""
    asked = {"repo": repo_id, "names": list(names), "number": mark.number, "heads": Jsonb(mark.heads)}
    return frozenset(row[0] for row in connection.execute(SINCE, asked).fetchall())


def outdate(
    connection: Any, repo_id: UUID, base: str, now: datetime, *, reached: Collection[int] | None = None
) -> frozenset[int]:
    """The branch `base` moved: make the merge state of the open pull requests into it not current (`OUTDATE`), of the
    numbers `reached` alone where the caller locked those before; the numbers written. The caller holds the lock of the
    repository's heads."""
    asked = {"repo": repo_id, "base": base, "now": now, "reached": None if reached is None else list(reached)}
    return frozenset(row[0] for row in connection.execute(OUTDATE, asked).fetchall())
