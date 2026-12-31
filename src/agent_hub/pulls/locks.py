"""The one lock order of the writers of a core repository's heads: its branches, checks and pull requests (ADR-3826,
third amendment, point 2).

Four writers hold rows of more than one of these tables in one transaction: the reconciliation's first page
(`reader._write_first`), the read of a pull request (`store.write_pull`), the hand-off of a push and that of a check
(`handoff._push`, `handoff._check`). A written check also locks every pull request of its head, through the trigger
`core_check_changed` of `hub.core_check`, between two checks of one writer. So no order of the rows alone serves all of
them, and two of them could each wait for a row the other one held. They follow this order:

1. the locks of the claims, where the writer writes a title (`tasks.lock_claims`);
2. the row of `hub.core_repo`, where the writer writes it (`store.write_repo`, the signs of a delivery), in a mode that
   lets the foreign keys of the other writers' rows pass;
3. the heads of the repository (`lock_heads`), which one of the four holds at a time;
4. the rows of `hub.core_branch`, `hub.core_pull` and `hub.core_check`; a statement that locks several pull requests
   takes them in the order of their numbers, so it also agrees with the writers of pull requests alone, which take no
   lock of the heads (`handoff.write_pull`, `merging.executor._base_moved`).

Whoever holds the heads waits for no lock of 1 or 2. All four run in the background, in short transactions without a
request to GitHub; no route of the Agent API takes the lock."""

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
