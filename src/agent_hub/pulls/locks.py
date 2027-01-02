"""The one lock order of the writers of a core repository's heads: its branches, checks and pull requests (ADR-3826,
third amendment, point 2, and fourth amendment, points 2 and 3).

Four writers hold rows of more than one of these tables in one transaction: the reconciliation's first page
(`reader._write_first`), the read of a pull request (`store.write_pull`), the hand-off of a push and that of a check
(`handoff._push`, `handoff._check`). A written check also locks every pull request of its head, through the trigger
`core_check_changed` of `hub.core_check`, between two checks of one writer. So no order of the rows alone serves all of
them, and two of them could each wait for a row the other one held. They follow this order:

1. the locks of the commits whose checks the writer writes (`sync.lock_head`), several in the order of their SHAs
   (`store.lock_branches`);
2. the row of `hub.core_repo`, where the writer writes it (`store.write_repo`, the signs of a delivery, the list's
   `sync._lock_claims`), in a mode that lets the foreign keys of the other writers' rows pass; a transaction that writes
   the rows of several repositories takes them in the order of their IDs, all in one go (the list; `heads.expire` and
   the states of the reader's pass, `reader._pass`, each in a transaction of its own; the signs of one delivery);
3. the heads of the repository (`lock_heads`), which one of the four holds at a time;
4. the locks of the claims, where the writer writes a title (`tasks.lock_claims`);
5. the rows of `hub.core_branch`, `hub.core_pull` and `hub.core_check`. Whoever writes several pull requests in one
   transaction locks all it reaches before it writes the first, in the order of their numbers (of several repositories:
   by the repository's ID first). So the four agree with the writers of pull requests that take no lock of the heads:
   the hand-off of a pull request (`handoff.write_pull`), the hub's own merge (`merging.executor._base_moved`), the
   counts of the release pull requests (`records.contained`) and the trigger of a repository
   (`hub.core_pull_claimed()`, which waits for no row in those of a link and a task). The trigger of a check locks the
   pull requests of its head itself, in this order, when the writer has not done so; none can join that head meanwhile,
   since every writer of a head holds the lock of its commit (point 1).

All four run in the background, in short transactions without a request to GitHub. No route of the Agent API takes the
lock of a commit or of the heads, but some change the claims (a device's involvement row, a task created, closed or
opened again). They wait for none of the locks above: they only try the lock of the claims, write the free rows of
`hub.core_pull` where they get it, and leave everything else to the job `pulls.claims` (`agent_hub.pulls.claims`), a
fifth writer that takes the heads, then the claims, and never waits for a row. Nobody who holds the claims waits for a
push, a check or a reconciliation to let the heads go. One wait stays: a new task takes the lock of its organization and
prefix (`hub.core_pull_title_lock`, one of 256), which the writer of a title holds while it waits for its row.
`tests/platform/hub/contexts/test_heads_lock_timing.py` measures the routes beside each holder.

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
