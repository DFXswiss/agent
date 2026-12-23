"""The rebuild of the mirror's fact tables by its own projector (ADR-2032 S3a, section 3.10 amendment of 2026-12-23).

The tables `gh_repo`, `gh_pull`, `gh_label`, `gh_comment` and `gh_a38_review` are written only from the append-only
`hub.github_delivery_raw`, each row naming its delivery in `seq` and written at its delivery's `received_at`. They are
not rebuilt by `agent-hub rebuild-projections`, whose one transaction holds an EXCLUSIVE lock on every mutable table
while it runs: a replay of every stored delivery there would hold every hub write for a time that grows without bound.
Their projector rebuilds them instead, in its normal bounded steps:

1. `agent-hub ghmirror rebuild` (`agent_hub.ghmirror.cli`) sets the marker `rebuild_requested_at` on the projector's
   row of `hub.gh_position` (`REQUEST`), audited `ghmirror.rebuild`;
2. the projector's next step takes the marker (`START`): it remembers the position reached as `replay_until` and starts
   clearing;
3. each further step deletes one batch of `BATCH` rows of the first table that still holds rows (`CLEAR`, by the
   primary key), in a transaction of its own; when all five are empty (`CLEARED`) the position goes back to 0;
4. the projector then takes the stored deliveries from the start, one per transaction as always, and up to
   `replay_until` it writes their rows only (`agent_hub.ghmirror.store.apply` without `record`): the replay writes no
   second copy of what is append-only or additive - no event of `gh_pull_event` (its rows stay, a replay's copy would
   be the same row), no reason of `gh_sync_reason` (the reasons are the record of the first projection and stay as they
   are), no count of `gh_count` (each delivery is counted once, at its first projection). A rebuild is so idempotent:
   two in a row end in the same rows, events, reasons and counts;
5. the step that reaches `replay_until` ends the rebuild (`replay_until` back to NULL); deliveries after it are
   projected as new ones.

The comparison (`agent_hub.ghmirror.compare`) pauses while a rebuild is requested, clears or replays. A request while a
rebuild runs starts it again and keeps the furthest position as `replay_until`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

TABLES = ("gh_a38_review", "gh_comment", "gh_label", "gh_pull", "gh_repo")
"""The mirror's tables the projector rebuilds, emptied in this order."""
BATCH = 2_000
"""Rows one step of the clearing deletes, each step a transaction of its own."""
CLEAR = {
    "gh_a38_review": (
        "DELETE FROM hub.gh_a38_review WHERE id = ANY(ARRAY(SELECT id FROM hub.gh_a38_review ORDER BY id LIMIT %s))"
    ),
    "gh_comment": (
        "DELETE FROM hub.gh_comment WHERE id = ANY(ARRAY(SELECT id FROM hub.gh_comment ORDER BY id LIMIT %s))"
    ),
    "gh_label": "DELETE FROM hub.gh_label WHERE id = ANY(ARRAY(SELECT id FROM hub.gh_label ORDER BY id LIMIT %s))",
    "gh_pull": "DELETE FROM hub.gh_pull WHERE id = ANY(ARRAY(SELECT id FROM hub.gh_pull ORDER BY id LIMIT %s))",
    "gh_repo": "DELETE FROM hub.gh_repo WHERE id = ANY(ARRAY(SELECT id FROM hub.gh_repo ORDER BY id LIMIT %s))",
}
"""One batch of each table, written out, so the scan of the hub's deletes (`tests/platform/hub/storage/test_history.py`)
reads each table."""
REQUEST = (
    "UPDATE hub.gh_position SET rebuild_requested_at = %s WHERE name = 'projector'"
    " RETURNING seq, replay_until, clearing"
)
START = (
    "UPDATE hub.gh_position SET clearing = true, replay_until = GREATEST(COALESCE(replay_until, 0), seq),"
    " rebuild_requested_at = NULL, moved_at = %s WHERE name = 'projector'"
)
CLEARED = (
    "UPDATE hub.gh_position SET clearing = false, seq = 0, replay_until = NULLIF(replay_until, 0), moved_at = %s"
    " WHERE name = 'projector'"
)
STATEMENTS = (*CLEAR.values(), REQUEST, START, CLEARED)
"""The statements of the rebuild beside the projector's; `tests/platform/hub/ghmirror/test_timing.py` times each."""


def request(connection: Any, now: datetime) -> dict[str, Any]:
    """Set the marker of a rebuild (module docstring, step 1); what the projector's row held."""
    seq, replay_until, clearing = connection.execute(REQUEST, (now,)).fetchone()  # the row is seeded by the migration
    return {"position": int(seq), "rebuilding": replay_until is not None or bool(clearing)}


def clear_step(connection: Any, now: datetime) -> str:
    """One step of the clearing (module docstring, step 3): the table it deleted rows of, or `cleared` when every table
    is empty and the position went back to 0."""
    for table in TABLES:
        if connection.execute(CLEAR[table], (BATCH,)).rowcount:
            return table
    connection.execute(CLEARED, (now,))
    return "cleared"
