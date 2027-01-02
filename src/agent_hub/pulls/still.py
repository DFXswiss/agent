"""The kept facts of a pull request after a write of its row that says nothing of them (ADR-3487).

Every change of a column of `hub.core_pull` moves `changed_at` but those its trigger leaves out, and facts older than
that time decide nothing (`hubfacts.fresh`). Two writes after a Ready change a column and no fact:

- the delivery of a Ready the row already shows (`handoff.write_pull`): GitHub's time of the last change alone is new;
- a read for which GitHub had not computed the merge state yet, and the read after it that has it again
  (`store.write_pull`): only `mergeable_pending_since` comes and goes, while the last state, `clean`, stays current.

Red before: the facts kept across a Ready of the hub were old again seconds later and the merge waited for a whole build
(DFXswiss/backend#7637, two minutes).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

FRESH = (
    "UPDATE hub.core_pull_facts f SET source_read_at = p.changed_at FROM hub.core_pull p"
    " WHERE f.repo_id = %(repo)s AND f.number = %(number)s AND p.repo_id = f.repo_id AND p.number = f.number"
    " AND p.state = 'open' AND NOT p.draft AND f.head_sha = p.head_sha AND f.base_ref = p.base AND f.failure IS NULL"
    " AND f.source_read_at >= %(before)s AND f.source_read_at < p.changed_at"
    " AND f.facts -> 'draft' = 'false'::jsonb AND f.facts -> 'mergeable' = 'true'::jsonb"
)
"""By the keys of the two rows. Only facts of a mergeable head out of draft that knew the row right before the write
(`before`): any other ones miss something and are built again as before."""


def known(connection: Any, repo_id: UUID, number: int, before: datetime) -> bool:
    """The write of this transaction moved `changed_at` from `before` and said nothing of the facts: they know it.
    Whether there were such facts."""
    return bool(connection.execute(FRESH, {"repo": repo_id, "number": number, "before": before}).rowcount)
