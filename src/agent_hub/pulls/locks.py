"""The one lock order of the writers of a core repository's heads: its branches, checks and pull requests (ADR-3826,
third amendment, point 2).

Four writers hold rows of more than one of these tables in one transaction: the reconciliation's first page
(`reader._write_first`), the read of a pull request (`store.write_pull`), the hand-off of a push and that of a check
(`handoff._push`, `handoff._check`). A written check also locks every pull request of its head, through the trigger
`core_check_changed` of `hub.core_check`, between two checks of one writer. So no order of the rows alone serves all of
them, and two of them could each wait for a row the other one held. They follow this order:

1. the locks of the commits whose checks the writer writes (`sync.lock_head`), several in the order of their SHAs
   (`store.lock_branches`);
2. the row of `hub.core_repo`, where the writer writes it (`store.write_repo`, the signs of a delivery, the list's
   `sync._lock_claims`), in a mode that lets the foreign keys of the other writers' rows pass;
3. the heads of the repository (`lock_heads`), which one of the four holds at a time;
4. the locks of the claims, where the writer writes a title (`tasks.lock_claims`);
5. the rows of `hub.core_branch`, `hub.core_pull` and `hub.core_check`; a statement that locks several pull requests
   takes them in the order of their numbers, so it also agrees with the writers of pull requests alone, which take no
   lock of the heads (`handoff.write_pull`, `merging.executor._base_moved`).

All four run in the background, in short transactions without a request to GitHub. No route of the Agent API takes the
lock of a commit or of the heads, but some take that of the claims (a device's involvement row, a task created, closed
or opened again) and then write rows of `hub.core_pull`. So both come before the claims: nobody who holds the claims
waits for a push, a check or a reconciliation to let them go. Such a route still waits for the rows one of them holds,
and the time of that hold is part of the route's: `tests/platform/hub/contexts/test_heads_lock_timing.py` measures it.

One more writer writes several checks in one transaction, under the lock of their commit but without that of the heads:
`_merge_checks` of `agent_hub.automerge.hubfacts`, those of the commit with which GitHub tries a merge. That is harmless
as long as no pull request and no listed branch has that commit as its head: then their trigger locks no pull request,
and none of the four writes a check of it."""

from __future__ import annotations

from typing import Any
from uuid import UUID


def lock_heads(connection: Any, repo_id: UUID) -> None:
    """Take the transaction-level advisory lock of the repository's heads (module docstring, 3), reentrant within the
    transaction."""
    connection.execute(
        "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('core_heads:' || %s::uuid, 0))",
        (repo_id,),
    )
